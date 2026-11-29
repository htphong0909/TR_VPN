import ctypes
from typing import Optional


class NullSplash:
    """No-op splash controller used in headless mode and unit tests."""

    def set_status(self, text: str) -> None:
        pass

    def set_progress(self, percent: Optional[int]) -> None:
        pass

    def show_error(self, title: str, message: str) -> None:
        pass

    def close(self) -> None:
        pass


class WinFormsSplash(NullSplash):
    """Lightweight startup progress dialog using pythonnet WinForms without web/fastapi deps."""

    def __init__(self, title: str = "Auto Korea VPN - Kiem tra cap nhat"):
        self._form = None
        self._label = None
        self._bar = None
        self._wf = None
        self._title = title

    def _ensure_ui(self) -> None:
        if self._form is not None:
            return
        try:
            import clr

            clr.AddReference("System.Windows.Forms")
            clr.AddReference("System.Drawing")
            import System.Drawing as Drawing
            import System.Windows.Forms as WinForms

            self._wf = WinForms
            form = WinForms.Form()
            form.Text = self._title
            form.Size = Drawing.Size(440, 145)
            form.FormBorderStyle = WinForms.FormBorderStyle.FixedDialog
            form.MaximizeBox = False
            form.MinimizeBox = False
            form.StartPosition = WinForms.FormStartPosition.CenterScreen
            form.BackColor = Drawing.Color.FromArgb(15, 23, 42)
            form.ForeColor = Drawing.Color.White

            lbl = WinForms.Label()
            lbl.Text = "Dang kiem tra toan ven tep ung dung..."
            lbl.Location = Drawing.Point(20, 20)
            lbl.Size = Drawing.Size(390, 32)
            lbl.Font = Drawing.Font("Segoe UI", 9.5)

            bar = WinForms.ProgressBar()
            bar.Location = Drawing.Point(20, 62)
            bar.Size = Drawing.Size(390, 22)
            bar.Style = WinForms.ProgressBarStyle.Marquee

            form.Controls.Add(lbl)
            form.Controls.Add(bar)
            form.Show()
            WinForms.Application.DoEvents()

            self._form = form
            self._label = lbl
            self._bar = bar
        except Exception:
            self._form = None

    def set_status(self, text: str) -> None:
        self._ensure_ui()
        if self._form is not None and self._label is not None and self._wf is not None:
            try:
                self._label.Text = text
                self._wf.Application.DoEvents()
            except Exception:
                pass

    def set_progress(self, percent: Optional[int]) -> None:
        self._ensure_ui()
        if self._form is not None and self._bar is not None and self._wf is not None:
            try:
                if percent is None:
                    self._bar.Style = self._wf.ProgressBarStyle.Marquee
                else:
                    self._bar.Style = self._wf.ProgressBarStyle.Continuous
                    self._bar.Value = max(0, min(100, int(percent)))
                self._wf.Application.DoEvents()
            except Exception:
                pass

    def show_error(self, title: str, message: str) -> None:
        self.close()
        try:
            ctypes.windll.user32.MessageBoxW(0, message, title, 16)
        except Exception:
            pass

    def close(self) -> None:
        if self._form is not None:
            try:
                self._form.Close()
                self._form.Dispose()
            except Exception:
                pass
            self._form = None
