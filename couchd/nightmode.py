#!/usr/bin/env python3
"""Night mode for the "CouchOS Cinema" sink.

Kodi plays into CouchOS Cinema, a PipeWire filter-chain sink (roles/audio)
that takes 5.1 and mixes it down for the TV's two speakers:

  mix (centre, surrounds, LFE into L/R) -> compressor -> peak limiter

Off is the standard ITU downmix (centre and surrounds at -3 dB, no LFE) and
only the limiter acts. Night mode sets the filter's controls at runtime, so
nothing reopens and the switch is instant: dialogue (centre) about +7 dB
over off, surrounds quieter, and a compressor that lifts quiet speech and
holds back explosions. Stereo sources only get the compressor.

The choice lives in a file, so it survives restarts: filter-chain.service
runs `nightmode.py apply` after it starts (the filter comes back with the
config's defaults, which are off).

    nightmode.py on|off|apply|status
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

NODE = "couchos_cinema"
STATE = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "couchos" / "night-mode"


def _mix(front: float, centre: float, rear: float, lfe: float) -> dict[str, float]:
    # The mixer's inputs (roles/audio config): 1 front, 2 centre, 3 rear, 4 LFE.
    gains = {1: front, 2: centre, 3: rear, 4: lfe}
    return {f"{side}:Gain {n}": g for side in ("left", "right") for n, g in gains.items()}


PRESETS: dict[bool, dict[str, float]] = {
    False: {
        **_mix(1.0, 0.707, 0.707, 0.0),
        "comp:Threshold level (dB)": -30.0,
        "comp:Ratio (1:n)": 1.0,
        "comp:Makeup gain (dB)": 0.0,
    },
    True: {
        **_mix(1.0, 1.6, 0.5, 0.0),
        # Dialogue in film sits around -25..-30 dBFS: above -30 everything is
        # squeezed 4:1, then lifted 10 dB. The limiter catches what is left.
        "comp:Threshold level (dB)": -30.0,
        "comp:Ratio (1:n)": 4.0,
        "comp:Makeup gain (dB)": 10.0,
    },
}


def _run(*argv: str) -> subprocess.CompletedProcess:
    return subprocess.run(argv, capture_output=True, text=True, timeout=10, check=False)


def wanted() -> bool:
    try:
        return STATE.read_text().strip() == "on"
    except OSError:
        return False


def current() -> dict[str, float] | None:
    """The filter's controls now, None when the sink isn't there."""
    try:
        nodes = json.loads(_run("pw-dump", NODE).stdout or "[]")
    except json.JSONDecodeError:
        return None
    for node in nodes:
        for props in (node.get("info") or {}).get("params", {}).get("Props", []):
            params = props.get("params")
            if params and any(str(key).startswith("comp:") for key in params[::2]):
                return dict(zip(params[::2], params[1::2]))
    return None


def apply(on: bool) -> bool:
    """Set the filter's controls; False when the sink isn't there."""
    if current() is None:
        return False
    pairs = " ".join(f'"{key}" {value}' for key, value in PRESETS[on].items())
    _run("pw-cli", "set-param", NODE, "Props", f"{{ params = [ {pairs} ] }}")
    return True


def set_night(on: bool) -> bool:
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text("on\n" if on else "off\n")
    return apply(on)


def status() -> dict:
    controls = current()
    night = wanted()
    return {
        "night": night,
        # The sink is up and has the wanted controls.
        "active": controls is not None
        and all(abs(controls.get(key, 1e9) - value) < 1e-3 for key, value in PRESETS[night].items()),
    }


def main(argv: list[str]) -> int:
    command = argv[1] if len(argv) > 1 else "status"
    if command in ("on", "off"):
        set_night(command == "on")
    elif command == "apply":
        # Right after filter-chain.service starts the sink may not be there yet.
        deadline = time.monotonic() + 15
        while not apply(wanted()):
            if time.monotonic() > deadline:
                print(f"{NODE} did not appear", file=sys.stderr)
                return 1
            time.sleep(0.5)
    elif command != "status":
        print(__doc__.rsplit("\n\n", 1)[-1].strip(), file=sys.stderr)
        return 2
    print(json.dumps(status()))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
