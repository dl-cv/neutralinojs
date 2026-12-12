"""验证无边框窗口顶部边缘（含左上、右上角）原生缩放热区支持，不干扰输入桌面。"""

import ctypes as C
from ctypes import wintypes as W
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
WEBVIEW_HEADER = (ROOT / "lib/webview/webview.h").read_text(encoding="utf-8")
STRIP_HEADER = (ROOT / "lib/webview/top_resize_strip.h").read_text(encoding="utf-8")

PROBE_CPP = r'''
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <windowsx.h>
#include <cstdio>
#include "top_resize_strip.h"
#pragma comment(lib, "user32.lib")
#pragma comment(lib, "dwmapi.lib")
#pragma comment(lib, "gdi32.lib")

struct ProbeState {
    webview::top_resize_strip strip;
    bool captureNc = false, visibleDuringForward = true;
    UINT lastMsg = 0; WPARAM lastWp = 0; int ncCount = 0, enters = 0, exits = 0;
};

static void pump(int n = 4) {
    MSG m{};
    for (int i = 0; i < n; ++i) {
        while (PeekMessageW(&m, nullptr, 0, 0, PM_REMOVE)) { TranslateMessage(&m); DispatchMessageW(&m); }
        Sleep(10);
    }
}

static LRESULT CALLBACK wnd_proc(HWND h, UINT m, WPARAM wp, LPARAM lp) {
    auto* s = reinterpret_cast<ProbeState*>(GetWindowLongPtrW(h, GWLP_USERDATA));
    switch (m) {
    case WM_NCCALCSIZE: {
        RECT b{}; AdjustWindowRectEx(&b, static_cast<DWORD>(GetWindowLongPtrW(h, GWL_STYLE) & ~WS_CAPTION), FALSE, 0);
        auto* sz = reinterpret_cast<NCCALCSIZE_PARAMS*>(lp);
        sz->rgrc[0].left += -b.left; sz->rgrc[0].right -= b.right; sz->rgrc[0].bottom -= b.bottom;
        return 0;
    }
    case WM_WINDOWPOSCHANGED:
    case WM_STYLECHANGED:
    case WM_DPICHANGED: { LRESULT r = DefWindowProcW(h, m, wp, lp); if (s) s->strip.sync(h); return r; }
    case WM_ENTERSIZEMOVE:
    case WM_EXITSIZEMOVE:
        if (s) { if (m == WM_ENTERSIZEMOVE) s->enters++; else s->exits++; s->strip.set_paused(m == WM_ENTERSIZEMOVE, h); }
        return DefWindowProcW(h, m, wp, lp);
    case WM_ACTIVATE: if (s) s->strip.sync(h); break;
    case WM_TIMER:
        if (wp == 99) { KillTimer(h, 99); PostMessageW(h, WM_KEYDOWN, VK_ESCAPE, 0); PostMessageW(h, WM_LBUTTONUP, 0, 0); return 0; }
        break;
    case WM_NCLBUTTONDOWN:
    case WM_NCLBUTTONDBLCLK:
        if (s) {
            s->lastMsg = m; s->lastWp = wp; s->ncCount++;
            s->visibleDuringForward = IsWindowVisible(s->strip.handle()) != FALSE;
            if (s->captureNc) return 0;
        }
        break;
    case WM_DESTROY: if (s) s->strip.destroy(); PostQuitMessage(0); return 0;
    }
    return DefWindowProcW(h, m, wp, lp);
}

#define CHECK(c, msg) do { if (!(c)) { std::fprintf(stderr, "FAIL: %s\n", msg); return 1; } } while (0)

int main() {
    SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE);
    HINSTANCE hi = GetModuleHandleW(nullptr);
    WNDCLASSEXW wc{ sizeof(wc), 0, wnd_proc, 0, 0, hi, nullptr, nullptr, reinterpret_cast<HBRUSH>(COLOR_WINDOW + 1), nullptr, L"ProbeTopResize", nullptr };
    CHECK(RegisterClassExW(&wc) != 0, "register");
    ProbeState s;
    HWND owner = CreateWindowW(L"ProbeTopResize", L"P", WS_OVERLAPPEDWINDOW, 99999999, CW_USEDEFAULT, 640, 480, nullptr, nullptr, hi, nullptr);
    CHECK(owner, "owner");
    SetWindowLongPtrW(owner, GWLP_USERDATA, reinterpret_cast<LONG_PTR>(&s));
    s.strip.attach(owner);
    HWND strip = s.strip.handle();
    CHECK(strip && IsWindow(strip), "strip");
    s.strip.sync(owner); pump(2);
    CHECK(!IsWindowVisible(strip), "fake-hidden hidden");

    SetWindowPos(owner, nullptr, 120, 100, 800, 600, SWP_NOZORDER | SWP_NOACTIVATE);
    SetWindowLongPtrW(owner, GWL_STYLE, (GetWindowLongPtrW(owner, GWL_STYLE) & ~(WS_CAPTION | WS_THICKFRAME)) | WS_SIZEBOX);
    SetWindowPos(owner, nullptr, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED);
    ShowWindow(owner, SW_SHOW); SetForegroundWindow(owner); pump();

    RECT wr{}, sr{}, cr{}; POINT ctl{ 0, 0 };
    GetWindowRect(owner, &wr); GetClientRect(owner, &cr); GetWindowRect(strip, &sr);
    POINT cbr{ cr.right, cr.bottom };
    ClientToScreen(owner, &ctl); ClientToScreen(owner, &cbr);
    UINT dpi = GetDpiForWindow(owner); if (!dpi) dpi = 96;
    int outer = MulDiv(4, dpi, 96), inner = MulDiv(3, dpi, 96); if (outer < 4) outer = 4; if (inner < 3) inner = 3;
    CHECK(IsWindowVisible(strip) && sr.left == wr.left && sr.right == wr.right && sr.top == ctl.y - outer && sr.bottom == ctl.y + inner, "rect");
    CHECK(GetWindow(owner, GW_HWNDPREV) == strip, "z-order");
    CHECK(SendMessageW(strip, WM_MOUSEACTIVATE, reinterpret_cast<WPARAM>(owner), MAKELPARAM(HTCLIENT, WM_LBUTTONDOWN)) == MA_NOACTIVATE, "noactivate");

    s.captureNc = true;
    int lx = (ctl.x - sr.left) + 2, mx = (sr.right - sr.left) / 2, rx = (cbr.x - sr.left) - 2, py = outer + 1;
    SendMessageW(strip, WM_LBUTTONDOWN, MK_LBUTTON, MAKELPARAM(lx, py));
    CHECK(s.lastMsg == WM_NCLBUTTONDOWN && s.lastWp == HTTOPLEFT && !s.visibleDuringForward && IsWindowVisible(strip), "HTTOPLEFT");
    SendMessageW(strip, WM_LBUTTONDOWN, MK_LBUTTON, MAKELPARAM(mx, py));
    CHECK(s.lastMsg == WM_NCLBUTTONDOWN && s.lastWp == HTTOP && !s.visibleDuringForward && IsWindowVisible(strip), "HTTOP");
    SendMessageW(strip, WM_LBUTTONDOWN, MK_LBUTTON, MAKELPARAM(rx, py));
    CHECK(s.lastMsg == WM_NCLBUTTONDOWN && s.lastWp == HTTOPRIGHT && !s.visibleDuringForward && IsWindowVisible(strip), "HTTOPRIGHT");
    SendMessageW(strip, WM_LBUTTONDBLCLK, MK_LBUTTON, MAKELPARAM(mx, py));
    CHECK(s.lastMsg == WM_NCLBUTTONDBLCLK && s.lastWp == HTTOP && !s.visibleDuringForward && IsWindowVisible(strip), "dblclick");

    s.captureNc = false;
    SetTimer(owner, 99, 80, nullptr);
    SendMessageW(strip, WM_LBUTTONDOWN, MK_LBUTTON, MAKELPARAM(mx, py));
    KillTimer(owner, 99); pump(2);
    CHECK(s.enters > 0 && s.exits > 0 && IsWindowVisible(strip), "native resize loop");

    SetWindowPos(owner, nullptr, -500, -200, 900, 620, SWP_NOZORDER | SWP_NOACTIVATE); pump(2);
    GetWindowRect(owner, &wr); GetWindowRect(strip, &sr); ctl = POINT{ 0, 0 }; ClientToScreen(owner, &ctl);
    CHECK(sr.left == wr.left && sr.right == wr.right && sr.top == ctl.y - outer && sr.bottom == ctl.y + inner, "negative coords");

    for (UINT sw : { SW_MAXIMIZE, SW_MINIMIZE, SW_HIDE }) {
        ShowWindow(owner, sw); pump(3); CHECK(!IsWindowVisible(strip), "hidden state");
        ShowWindow(owner, sw == SW_HIDE ? SW_SHOW : SW_RESTORE); pump(3); CHECK(IsWindowVisible(strip), "restored state");
    }
    LONG_PTR st = GetWindowLongPtrW(owner, GWL_STYLE);
    SetWindowLongPtrW(owner, GWL_STYLE, st & ~WS_THICKFRAME);
    SetWindowPos(owner, nullptr, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED); pump(2);
    CHECK(!IsWindowVisible(strip), "no thickframe");
    SetWindowLongPtrW(owner, GWL_STYLE, st);
    SetWindowPos(owner, nullptr, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED); pump(2);
    CHECK(IsWindowVisible(strip), "thickframe back");

    HWND popup = CreateWindowW(L"STATIC", L"Pop", WS_POPUP | WS_CAPTION | WS_VISIBLE, 100, 100, 200, 150, owner, nullptr, hi, nullptr);
    SetWindowPos(popup, HWND_TOP, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE);
    s.strip.sync(owner); pump(2);
    CHECK(GetWindow(owner, GW_HWNDPREV) == strip && GetWindow(strip, GW_HWNDPREV) == popup, "popup above strip");
    DestroyWindow(popup);

    SetWindowPos(owner, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE); s.strip.sync(owner); pump(2);
    CHECK((GetWindowLongPtrW(strip, GWL_EXSTYLE) & WS_EX_TOPMOST) != 0, "topmost on");
    SetWindowPos(owner, HWND_NOTOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE); s.strip.sync(owner); pump(2);
    CHECK((GetWindowLongPtrW(strip, GWL_EXSTYLE) & WS_EX_TOPMOST) == 0, "topmost off");

    DestroyWindow(owner); pump(3);
    CHECK(!IsWindow(strip), "destroyed");
    std::printf("{\"passed\":true,\"nc_count\":%d}\n", s.ncCount);
    return 0;
}
'''


def find_vs_devcmd() -> str:
    for root in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles")):
        if root and (p := Path(root) / "Microsoft Visual Studio/Installer/vswhere.exe").is_file():
            inst = subprocess.check_output(
                [str(p), "-latest", "-products", "*", "-requires", "Microsoft.VisualStudio.Component.VC.Tools.x86.x64", "-property", "installationPath"],
                text=True, encoding="utf-8",
            ).strip().splitlines()[-1]
            if (dev := Path(inst) / "Common7/Tools/vsdevcmd.bat").is_file():
                return str(dev)
    raise FileNotFoundError("未找到 vsdevcmd.bat")


def run_isolated(exe: Path, work: Path) -> tuple[int, str, str]:
    u32, k32 = C.WinDLL("user32", use_last_error=True), C.WinDLL("kernel32", use_last_error=True)
    name = "DLCV_top_" + secrets.token_hex(6)
    desk = u32.CreateDesktopW(W.LPCWSTR(name), None, None, 0, 0x00C3, None)
    if not desk:
        raise C.WinError(C.get_last_error())

    class SA(C.Structure):
        _fields_ = [("nLength", W.DWORD), ("lpSecurityDescriptor", C.c_void_p), ("bInheritHandle", W.BOOL)]

    class SI(C.Structure):
        _fields_ = [("cb", W.DWORD), ("lpReserved", W.LPWSTR), ("lpDesktop", W.LPWSTR), ("lpTitle", W.LPWSTR),
                    ("dwX", W.DWORD), ("dwY", W.DWORD), ("dwXSize", W.DWORD), ("dwYSize", W.DWORD),
                    ("dwXCountChars", W.DWORD), ("dwYCountChars", W.DWORD), ("dwFillAttribute", W.DWORD),
                    ("dwFlags", W.DWORD), ("wShowWindow", W.WORD), ("cbReserved2", W.WORD),
                    ("lpReserved2", C.c_void_p), ("hStdInput", W.HANDLE), ("hStdOutput", W.HANDLE), ("hStdError", W.HANDLE)]

    class PI(C.Structure):
        _fields_ = [("hProcess", W.HANDLE), ("hThread", W.HANDLE), ("dwProcessId", W.DWORD), ("dwThreadId", W.DWORD)]

    sa = SA(C.sizeof(SA), None, True)
    out_p, err_p = work / "out.txt", work / "err.txt"
    h_out = k32.CreateFileW(W.LPCWSTR(str(out_p)), 0x40000000, 3, C.byref(sa), 2, 0x80, None)
    h_err = k32.CreateFileW(W.LPCWSTR(str(err_p)), 0x40000000, 3, C.byref(sa), 2, 0x80, None)
    pi = PI()
    try:
        si = SI(cb=C.sizeof(SI), lpDesktop=name, dwFlags=0x100, hStdOutput=h_out, hStdError=h_err)
        if not k32.CreateProcessW(None, C.create_unicode_buffer(f'"{exe}"'), None, None, True, subprocess.CREATE_NO_WINDOW, None, W.LPCWSTR(str(work)), C.byref(si), C.byref(pi)):
            raise C.WinError(C.get_last_error())
        k32.CloseHandle(h_out); h_out = None
        k32.CloseHandle(h_err); h_err = None
        if k32.WaitForSingleObject(pi.hProcess, 15000) != 0:
            k32.TerminateProcess(pi.hProcess, 1); k32.WaitForSingleObject(pi.hProcess, 5000)
            raise TimeoutError("隔离探针超时")
        rc = W.DWORD(1)
        k32.GetExitCodeProcess(pi.hProcess, C.byref(rc))
        return int(rc.value), out_p.read_text(encoding="utf-8", errors="replace"), err_p.read_text(encoding="utf-8", errors="replace")
    finally:
        for h in (pi.hThread, pi.hProcess, h_out, h_err):
            if h: k32.CloseHandle(h)
        u32.CloseDesktop(desk)


class TopResizeBorderStaticTests(unittest.TestCase):
    def test_webview_integrates_top_resize_strip_and_keeps_native_hooks(self):
        self.assertIn('#include "top_resize_strip.h"', WEBVIEW_HEADER)
        self.assertIn("sz->rgrc[0].top += 0;", WEBVIEW_HEADER)
        self.assertIn("put_IsNonClientRegionSupportEnabled(TRUE)", WEBVIEW_HEADER)
        for token in ("top_resize_strip m_topResizeStrip;", "m_topResizeStrip.attach(m_window);",
                      "m_topResizeStrip.sync(", "set_paused(", "m_topResizeStrip.destroy();"):
            self.assertIn(token, WEBVIEW_HEADER)

    def test_strip_uses_non_activating_layered_owned_window(self):
        for token in ("WS_EX_LAYERED | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE", "return MA_NOACTIVATE;", "SetLayeredWindowAttributes(strip, 0, 1, LWA_ALPHA);"):
            self.assertIn(token, STRIP_HEADER)


@unittest.skipUnless(sys.platform == "win32", "Windows only")
class TopResizeBorderDesktopTests(unittest.TestCase):
    def test_isolated_desktop_win32_top_resize_lifecycle(self):
        devcmd, inc = find_vs_devcmd(), ROOT / "lib" / "webview"
        with tempfile.TemporaryDirectory(prefix="neu-top-", ignore_cleanup_errors=True) as tmp:
            w = Path(tmp)
            cpp, exe = w / "probe.cpp", w / "probe.exe"
            cpp.write_text(PROBE_CPP, encoding="utf-8")
            comp = subprocess.run(
                f'call "{devcmd}" -host_arch=x64 -arch=x64 && cl /nologo /std:c++17 /utf-8 /EHsc /DUNICODE /D_UNICODE /I "{inc}" "{cpp}" /Fe:"{exe}" /Fo:"{w / "probe.obj"}"',
                cwd=str(w), shell=True, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
            )
            self.assertEqual(comp.returncode, 0, msg=comp.stdout + "\n" + comp.stderr)
            rc, out, err = run_isolated(exe, w)
            self.assertEqual(rc, 0, msg=out + "\n" + err)
            data = json.loads(out.strip().splitlines()[-1])
            self.assertTrue(data.get("passed") and data.get("nc_count") == 5, msg=out)


if __name__ == "__main__":
    unittest.main()
