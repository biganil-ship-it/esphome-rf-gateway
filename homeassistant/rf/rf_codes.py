#!/usr/bin/env python3
"""RF code store and learning helper for the RF Gateway.

Lives in /config/rf/ next to the file it manages (rf_codes.json).
Home Assistant runs it through shell_command.rf_codes and reads what it
prints (one JSON object on stdout). Exit code 0 = ok, 1 = refused or
failed; the "error" field then says why.

Commands
  get    DEVICE BUTTON                 the stored code (timings, gap, frequency)
  list                                 every device and button, with when saved
  save   DEVICE BUTTON FREQ GAP CSV [replace]
                                       store a code; refuses to overwrite an
                                       existing button unless "replace" is given
  delete DEVICE BUTTON                 remove one button
  rename DEVICE BUTTON NEWDEVICE NEWBUTTON
  frame  CSV                           one raw Learn Mode capture -> one clean copy
                                       of the signal ("GAP@TIMINGS"), or why not
  pick   NEEDED SPAN BACKGROUND PRESSES
                                       the button = the same signal heard NEEDED
                                       times within SPAN seconds and not among the
                                       BACKGROUND signals; items are ';'-separated,
                                       '-' for none

Names are lowercase letters, digits and underscores only. Timings are
microseconds, positive = carrier on, negative = carrier off, comma
separated with no spaces. Nothing here talks to the radio: Home Assistant
sends the stored timings to the gateway (esphome.rf_gateway_send_raw).

Safety
  - Codes marked "protected" (the ones the fans and kitchen lights use)
    can be re-learned with Replace but never deleted or renamed here.
  - Every change is written to a temporary file, flushed to disk, and only
    then renamed over rf_codes.json, so a power cut can never leave a half
    written file. The previous file is kept as rf_codes.json.bak.
  - A lock file stops two changes running at the same moment.
  - Python standard library only.

2026-12-20 v1.1 learning hardened after the first real test caught a
                neighbour's 433 MHz sensor as a press: 'clean' (two presses)
                replaced by 'frame' + 'pick' (same signal 3 times within
                10 s, background signals ignored).
2026-12-20 v1.0 first version.
"""

import datetime
import fcntl
import json
import os
import re
import shutil
import statistics
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
CODES = os.path.join(HERE, "rf_codes.json")
BACKUP = CODES + ".bak"
LOCK = os.path.join(HERE, ".rf_codes.lock")

NAME_RE = re.compile(r"^[a-z0-9_]{1,40}$")

# Limits for what counts as a real code.
MIN_PULSES = 16            # shorter than this is noise, not a button
MAX_PULSES = 1000          # longer than this is not one frame
MAX_PULSE_US = 100000      # 0.1 s
FRAME_GAP_US = 3000        # a silence longer than this ends one copy of the signal
MATCH_TOLERANCE = 0.25     # two presses match if every pulse is within 25 %
DEFAULT_GAP_US = 10000     # used only if a capture holds a single copy
ROUND_US = 10              # store timings rounded to 10 microseconds

# Bands the CC1101 radio can use; the board refuses anything else.
BANDS_MHZ = ((300.0, 348.0), (387.0, 464.0), (779.0, 928.0))


# ---------------------------------------------------------------- output

def reply(ok, **fields):
    fields["ok"] = ok
    print(json.dumps(fields, separators=(",", ":")))
    sys.exit(0 if ok else 1)


def fail(message):
    reply(False, error=message)


# ---------------------------------------------------------------- checks

def check_name(kind, value):
    if not NAME_RE.match(value):
        fail(f"{kind} '{value}' must be 1-40 lowercase letters, digits or underscores")
    return value


def parse_timings(text, what):
    if not text or not re.match(r"^-?\d+(,-?\d+)*$", text):
        fail(f"{what}: timings must be whole numbers separated by commas")
    values = [int(v) for v in text.split(",")]
    if len(values) > 20000:
        fail(f"{what}: too many timings ({len(values)})")
    if any(v == 0 or abs(v) > MAX_PULSE_US * 10 for v in values):
        fail(f"{what}: a timing is zero or impossibly long")
    return values


def parse_frequency(text):
    try:
        mhz = round(float(text), 3)
    except ValueError:
        fail(f"frequency '{text}' is not a number")
    if not any(low <= mhz <= high for low, high in BANDS_MHZ):
        fail(f"{mhz} MHz is outside the radio's bands (300-348, 387-464, 779-928)")
    return mhz


def check_code(timings, gap_us):
    if not MIN_PULSES <= len(timings) <= MAX_PULSES:
        fail(f"a code needs {MIN_PULSES}-{MAX_PULSES} timings, got {len(timings)}")
    if timings[0] <= 0:
        fail("a code must start with the carrier on (a positive number)")
    for i in range(1, len(timings)):
        if (timings[i] > 0) == (timings[i - 1] > 0):
            fail(f"timings must alternate on/off (position {i + 1})")
    if any(abs(v) > MAX_PULSE_US for v in timings):
        fail("a single pulse is longer than 0.1 s")
    if not 0 <= gap_us <= 1000000:
        fail("gap must be between 0 and 1,000,000 microseconds")


# ---------------------------------------------------------------- file

def load():
    if not os.path.exists(CODES):
        return {}
    with open(CODES, encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        fail("rf_codes.json is not a JSON object; restore rf_codes.json.bak")
    return data


def store(data):
    temp = CODES + ".tmp"
    with open(temp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1, sort_keys=True)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    if os.path.exists(CODES):
        shutil.copy2(CODES, BACKUP)
    os.replace(temp, CODES)
    directory = os.open(HERE, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


class Locked:
    def __enter__(self):
        self.handle = open(LOCK, "w")
        fcntl.flock(self.handle, fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc):
        fcntl.flock(self.handle, fcntl.LOCK_UN)
        self.handle.close()


def now():
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M")


# ---------------------------------------------------------------- learning

def frames_of(capture):
    """Split one raw capture into copies of the signal.

    A remote repeats its code while the button is held, with a silence
    between copies. Cut at every silence longer than FRAME_GAP_US.
    Returns a list of (frame, gap_after) pairs; gap_after is None for the
    last copy, whose end the receiver can't measure.
    """
    frames, current = [], []
    for value in capture:
        if value < 0 and -value > FRAME_GAP_US:
            if current:
                frames.append((current, -value))
            current = []
            continue
        if not current and value < 0:
            continue                    # a frame starts with the carrier on
        current.append(value)
    if current:
        frames.append((current, None))
    # A copy ends on its last carrier-on pulse.
    cleaned = []
    for frame, gap in frames:
        while frame and frame[-1] < 0:
            frame = frame[:-1]
        if frame:
            cleaned.append((frame, gap))
    return cleaned


def rounded(value):
    return int(ROUND_US * round(value / ROUND_US))


def clean_capture(capture):
    """One clean copy from a capture, or (None, reason)."""
    frames = [(f, g) for f, g in frames_of(capture) if len(f) >= MIN_PULSES]
    if not frames:
        return None, None, "no complete signal in the capture"
    lengths = [len(f) for f, _ in frames]
    length = max(set(lengths), key=lambda n: (lengths.count(n), n))
    same = [(f, g) for f, g in frames if len(f) == length]
    if length > MAX_PULSES:
        return None, None, "signal too long to be a remote button"
    # Median of every position across the copies removes the jitter.
    frame = [rounded(statistics.median(f[i] for f, _ in same)) for i in range(length)]
    for i in range(length):
        signs = {f[i] > 0 for f, _ in same}
        if len(signs) != 1:
            return None, None, "copies in one press disagree"
    gaps = [g for _, g in same if g is not None]
    gap = rounded(statistics.median(gaps)) if gaps else DEFAULT_GAP_US
    return frame, gap, None


def matches(a, b):
    if len(a) != len(b):
        return f"different lengths ({len(a)} and {len(b)} pulses)"
    for i, (x, y) in enumerate(zip(a, b)):
        if (x > 0) != (y > 0):
            return f"pulse {i + 1} is on in one press and off in the other"
        if abs(x - y) > MATCH_TOLERANCE * max(abs(x), abs(y)):
            return f"pulse {i + 1} differs too much ({abs(x)} vs {abs(y)} us)"
    return None


def cmd_frame(csv):
    """Clean one raw Learn Mode capture into one copy of the signal.

    Prints item "GAP@TIMINGS" for Home Assistant to keep, or usable=false
    with the reason (static, too short, copies disagree).
    """
    capture = parse_timings(csv, "capture")
    frame, gap, why = clean_capture(capture)
    if why:
        reply(True, usable=False, reason=why)
    reply(True, usable=True, pulses=len(frame),
          item=f"{gap}@" + ",".join(str(v) for v in frame))


def parse_items(text, with_time):
    """Items from Home Assistant, separated by ';'. '-' means none.
    Each is TIME@GAP@TIMINGS (with_time) or GAP@TIMINGS."""
    if text == "-":
        return []
    items = []
    for part in text.split(";"):
        bits = part.split("@")
        if len(bits) != (3 if with_time else 2):
            fail(f"bad item '{part[:40]}'")
        try:
            when = float(bits[0]) if with_time else 0.0
            gap = int(bits[-2])
        except ValueError:
            fail(f"bad item '{part[:40]}'")
        items.append((when, gap, parse_timings(bits[-1], "item")))
    return items


def cmd_pick(needed, span, background, presses):
    """Find the button: the same signal heard NEEDED times within SPAN
    seconds, and not among the BACKGROUND signals heard before the person
    was asked to press. Prints found=true with the averaged code, or
    found=false with how many matching presses were heard so far.
    """
    try:
        needed, span = int(needed), float(span)
    except ValueError:
        fail("needed and span must be numbers")
    if not 2 <= needed <= 10 or not 1 <= span <= 120:
        fail("needed must be 2-10 and span 1-120 seconds")
    quiet = parse_items(background, with_time=False)
    heard = parse_items(presses, with_time=True)
    fresh = [h for h in heard
             if not any(matches(h[2], q[2]) is None for q in quiet)]
    best = []
    for when, _, frame in fresh:
        group = [h for h in fresh
                 if 0 <= h[0] - when <= span and matches(frame, h[2]) is None]
        if len(group) > len(best):
            best = group
    summary = dict(heard=len(best), usable=len(heard),
                   background=len(heard) - len(fresh))
    if len(best) < needed:
        reply(True, found=False, **summary)
    length = len(best[0][2])
    timings = [rounded(statistics.median(h[2][i] for h in best)) for i in range(length)]
    gap = rounded(statistics.median(h[1] for h in best))
    check_code(timings, gap)
    reply(True, found=True, pulses=length, gap_us=gap,
          timings=",".join(str(v) for v in timings), **summary)


# ---------------------------------------------------------------- commands

def cmd_get(device, button):
    entry = load().get(device, {}).get(button)
    if entry is None:
        fail(f"no code saved for {device} / {button}")
    reply(True, device=device, button=button, **entry)


def cmd_list():
    summary = {
        device: {button: entry.get("saved", "") for button, entry in sorted(buttons.items())}
        for device, buttons in sorted(load().items())
    }
    reply(True, count=sum(len(b) for b in summary.values()), codes=summary)


def cmd_save(device, button, freq, gap, csv, replace):
    mhz = parse_frequency(freq)
    try:
        gap_us = int(gap)
    except ValueError:
        fail(f"gap '{gap}' is not a whole number")
    timings = parse_timings(csv, "code")
    check_code(timings, gap_us)
    with Locked():
        data = load()
        existed = button in data.get(device, {})
        if existed and not replace:
            fail(f"{device} / {button} already exists; save again with Replace on")
        was_protected = existed and data[device][button].get("protected", False)
        data.setdefault(device, {})[button] = {
            "frequency_mhz": mhz,
            "gap_us": gap_us,
            "timings": timings,
            "saved": now(),
            "source": "learned",
        }
        if was_protected:
            data[device][button]["protected"] = True
        store(data)
    reply(True, saved=f"{device}/{button}", replaced=existed)


def refuse_if_protected(data, device, button, what):
    if data[device][button].get("protected"):
        fail(f"{device} / {button} is used by Home Assistant (fans or kitchen lights); "
             f"it can't be {what} here")


def cmd_delete(device, button):
    with Locked():
        data = load()
        if button not in data.get(device, {}):
            fail(f"no code saved for {device} / {button}")
        refuse_if_protected(data, device, button, "deleted")
        del data[device][button]
        if not data[device]:
            del data[device]
        store(data)
    reply(True, deleted=f"{device}/{button}")


def cmd_rename(device, button, new_device, new_button):
    with Locked():
        data = load()
        if button not in data.get(device, {}):
            fail(f"no code saved for {device} / {button}")
        refuse_if_protected(data, device, button, "renamed")
        if new_button in data.get(new_device, {}):
            fail(f"{new_device} / {new_button} already exists")
        entry = data[device].pop(button)
        if not data[device]:
            del data[device]
        data.setdefault(new_device, {})[new_button] = entry
        store(data)
    reply(True, renamed=f"{device}/{button} -> {new_device}/{new_button}")


def main(argv):
    if not argv:
        fail("no command given")
    command, args = argv[0], argv[1:]
    if command == "get" and len(args) == 2:
        cmd_get(check_name("device", args[0]), check_name("button", args[1]))
    elif command == "list" and not args:
        cmd_list()
    elif command == "save" and len(args) in (5, 6):
        if len(args) == 6 and args[5] != "replace":
            fail("the sixth word for save can only be 'replace'")
        cmd_save(check_name("device", args[0]), check_name("button", args[1]),
                 args[2], args[3], args[4], len(args) == 6)
    elif command == "delete" and len(args) == 2:
        cmd_delete(check_name("device", args[0]), check_name("button", args[1]))
    elif command == "rename" and len(args) == 4:
        cmd_rename(check_name("device", args[0]), check_name("button", args[1]),
                   check_name("new device", args[2]), check_name("new button", args[3]))
    elif command == "frame" and len(args) == 1:
        cmd_frame(args[0])
    elif command == "pick" and len(args) == 4:
        cmd_pick(args[0], args[1], args[2], args[3])
    else:
        fail(f"unknown command or wrong number of words: {' '.join(argv)}")


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except SystemExit:
        raise
    except Exception as exc:  # never print a traceback to Home Assistant
        reply(False, error=f"{type(exc).__name__}: {exc}")
