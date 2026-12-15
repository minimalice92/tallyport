# SPDX-License-Identifier: Apache-2.0
"""M0 spike: wxPython 4.3 runs, shows a tray icon and a window, and packs without numpy.

Windowed builds have no stdout, so results go to the file named by the first
argument (default: wx_spike_result.txt beside the executable). The app closes
itself after two seconds.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

T0 = time.perf_counter()

import wx  # noqa: E402
import wx.adv  # noqa: E402


def resource(name: str) -> str:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    return str(base / "assets" / "icons" / name)


def main() -> int:
    out = (
        Path(sys.argv[1])
        if len(sys.argv) > 1
        else Path(sys.executable).with_name("wx_spike_result.txt")
    )
    lines: list[str] = []
    app = wx.App(False)
    lines.append(f"wx_version={wx.version()}")
    lines.append(f"numpy_loaded={'numpy' in sys.modules}")
    frame = wx.Frame(None, title="M0 spike")
    frame.SetIcon(wx.Icon(resource("tallyport.ico"), wx.BITMAP_TYPE_ICO))
    wx.StaticText(frame, label="wxPython spike")
    frame.Show()
    tray = wx.adv.TaskBarIcon()
    lines.append(f"tray_available={wx.adv.TaskBarIcon.IsAvailable()}")
    lines.append(
        f"tray_set={tray.SetIcon(wx.Icon(resource('tray-ok.ico'), wx.BITMAP_TYPE_ICO), 'spike')}"
    )
    gauge = wx.Gauge(frame, range=1000)
    gauge.SetValue(420)
    lines.append(f"gauge_value={gauge.GetValue()}")

    def done() -> None:
        lines.append(f"ui_ready_ms={(time.perf_counter() - T0) * 1000:.0f}")
        tray.RemoveIcon()
        tray.Destroy()
        frame.Destroy()

    wx.CallLater(2000, done)
    app.MainLoop()
    lines.append("RESULT=PASS")
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
