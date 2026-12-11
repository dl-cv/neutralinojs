"""验证无边框窗口顶部边缘（含左上、右上角）原生缩放支持，不干扰输入桌面。"""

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
#include <string>
#include <vector>
#include "top_resize_strip.h"

#pragma comment(lib, "user32.lib")
#pragma comment(lib, "dwmapi.lib")
#pragma comment(lib, "gdi32.lib")

struct ProbeState {
    webview::top_resize_strip strip;
    HWND childWebview = nullptr;
    HWND ownedPopup = nullptr;
    bool captureNcActions = false;
    UINT lastNcMsg = 0;
    WPARAM lastNcWparam = 0;
    POINT lastNcPoint{ 0, 0 };
    bool visibleDuringForward = true;
    int ncCount = 0;
    int enterSizeMoveCount = 0;
    int exitSizeMoveCount = 0;
};

static void pump_messages(int rounds = 5) {
    MSG msg{};
    for (int i = 0; i < rounds; ++i) {
        while (PeekMessageW(&msg, nullptr, 0, 0, PM_REMOVE)) {
            TranslateMessage(&msg);
            DispatchMessageW(&msg);
        }
        Sleep(10);
    }
}

static LRESULT CALLBACK owner_wnd_proc(HWND hwnd, UINT msg, WPARAM wp, LPARAM lp) {
    auto* state = reinterpret_cast<ProbeState*>(GetWindowLongPtrW(hwnd, GWLP_USERDATA));
    switch (msg) {
    case WM_NCCALCSIZE: {
        RECT borderThickness{};
        SetRectEmpty(&borderThickness);
        AdjustWindowRectEx(&borderThickness,
            static_cast<DWORD>(GetWindowLongPtrW(hwnd, GWL_STYLE) & ~WS_CAPTION), FALSE, 0);
        borderThickness.left *= -1;
        borderThickness.top *= -1;
        auto* sz = reinterpret_cast<NCCALCSIZE_PARAMS*>(lp);
        sz->rgrc[0].top += 0;
        sz->rgrc[0].left += borderThickness.left;
        sz->rgrc[0].right -= borderThickness.right;
        sz->rgrc[0].bottom -= borderThickness.bottom;
        return 0;
    }
    case WM_SIZE:
        if (state && state->childWebview) {
            RECT cr{};
            GetClientRect(hwnd, &cr);
            MoveWindow(state->childWebview, 0, 0, cr.right, cr.bottom, TRUE);
        }
        break;
    case WM_NCHITTEST: {
        LRESULT hit = DefWindowProcW(hwnd, msg, wp, lp);
        if (hit == HTCLIENT && state) {
            POINT pt{ GET_X_LPARAM(lp), GET_Y_LPARAM(lp) };
            LRESULT topHit = state->strip.hit_test_owner(hwnd, pt);
            if (topHit != HTNOWHERE) {
                return topHit;
            }
        }
        return hit;
    }
    case WM_WINDOWPOSCHANGED: {
        LRESULT res = DefWindowProcW(hwnd, msg, wp, lp);
        if (state) {
            state->strip.sync(hwnd);
        }
        return res;
    }
    case WM_ENTERSIZEMOVE:
        if (state) {
            state->enterSizeMoveCount += 1;
            state->strip.on_enter_size_move();
        }
        return DefWindowProcW(hwnd, msg, wp, lp);
    case WM_EXITSIZEMOVE:
        if (state) {
            state->exitSizeMoveCount += 1;
            state->strip.on_exit_size_move(hwnd);
        }
        return DefWindowProcW(hwnd, msg, wp, lp);
    case WM_TIMER:
        if (wp == 99) {
            KillTimer(hwnd, 99);
            PostMessageW(hwnd, WM_KEYDOWN, VK_ESCAPE, 0);
            PostMessageW(hwnd, WM_LBUTTONUP, 0, 0);
            return 0;
        }
        break;
    case WM_STYLECHANGED:
    case WM_DPICHANGED: {
        LRESULT res = DefWindowProcW(hwnd, msg, wp, lp);
        if (state) {
            state->strip.sync(hwnd);
        }
        return res;
    }
    case WM_ACTIVATE:
        if (state) {
            state->strip.sync(hwnd);
        }
        break;
    case WM_NCLBUTTONDOWN:
    case WM_NCLBUTTONDBLCLK:
        if (state) {
            state->lastNcMsg = msg;
            state->lastNcWparam = wp;
            state->lastNcPoint = POINT{ GET_X_LPARAM(lp), GET_Y_LPARAM(lp) };
            state->visibleDuringForward = IsWindowVisible(state->strip.handle()) != FALSE;
            state->ncCount += 1;
            if (state->captureNcActions) {
                return 0;
            }
        }
        break;
    case WM_GETMINMAXINFO: {
        auto* mmi = reinterpret_cast<LPMINMAXINFO>(lp);
        mmi->ptMinTrackSize = POINT{ 400, 300 };
        return 0;
    }
    case WM_DESTROY:
        if (state) {
            state->strip.destroy();
        }
        PostQuitMessage(0);
        return 0;
    }
    return DefWindowProcW(hwnd, msg, wp, lp);
}

static bool fail(const char* msg) {
    std::fprintf(stderr, "PROBE_FAIL: %s\n", msg);
    return false;
}

#define CHECK(cond, msg) do { if (!(cond)) return fail(msg); } while (0)

static bool run_probe() {
    SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE);
    HINSTANCE hInst = GetModuleHandleW(nullptr);
    WNDCLASSEXW wc{};
    wc.cbSize = sizeof(wc);
    wc.lpfnWndProc = owner_wnd_proc;
    wc.hInstance = hInst;
    wc.hbrBackground = reinterpret_cast<HBRUSH>(COLOR_WINDOW + 1);
    wc.lpszClassName = L"NeutralinoTopResizeProbeOwner";
    CHECK(RegisterClassExW(&wc) != 0, "register owner class");

    ProbeState state;
    HWND owner = CreateWindowW(L"NeutralinoTopResizeProbeOwner", L"Probe", WS_OVERLAPPEDWINDOW,
        99999999, CW_USEDEFAULT, 640, 480, nullptr, nullptr, hInst, nullptr);
    CHECK(owner != nullptr, "create owner");
    SetWindowLongPtrW(owner, GWLP_USERDATA, reinterpret_cast<LONG_PTR>(&state));
    state.strip.attach(owner);
    HWND strip = state.strip.handle();
    CHECK(strip != nullptr && IsWindow(strip), "strip created");

    // 模拟全覆盖客户区的 WebView2 子窗口。
    state.childWebview = CreateWindowW(L"STATIC", L"", WS_CHILD | WS_VISIBLE,
        0, 0, 640, 480, owner, nullptr, hInst, nullptr);
    CHECK(state.childWebview != nullptr, "create child");

    // 模拟初始假隐藏期间不应显示热区条。
    state.strip.sync(owner);
    pump_messages(2);
    CHECK(!IsWindowVisible(strip), "fake-hidden must keep strip hidden");

    // 模拟 __undoFakeHidden + setBorderless + 正常大小位置。
    SetWindowPos(owner, nullptr, 120, 100, 800, 600, SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED);
    LONG_PTR style = GetWindowLongPtrW(owner, GWL_STYLE);
    style &= ~(WS_CAPTION | WS_THICKFRAME);
    style |= WS_SIZEBOX;
    SetWindowLongPtrW(owner, GWL_STYLE, style);
    SetWindowPos(owner, nullptr, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED);
    ShowWindow(owner, SW_SHOW);
    SetForegroundWindow(owner);
    pump_messages(4);

    // 1. 正常显示后校验位置、样式、Alpha 和 Z-order。
    CHECK(IsWindowVisible(strip), "strip visible after show");
    LONG_PTR stripEx = GetWindowLongPtrW(strip, GWL_EXSTYLE);
    CHECK((stripEx & WS_EX_LAYERED) && (stripEx & WS_EX_TOOLWINDOW) && (stripEx & WS_EX_NOACTIVATE), "strip exstyle");
    RECT winRect{}, clientRect{}, stripRect{};
    GetWindowRect(owner, &winRect);
    GetClientRect(owner, &clientRect);
    GetWindowRect(strip, &stripRect);
    POINT cTopLeft{ 0, 0 };
    POINT cBottomRight{ clientRect.right, clientRect.bottom };
    ClientToScreen(owner, &cTopLeft);
    ClientToScreen(owner, &cBottomRight);
    UINT dpi = webview::top_resize_strip::get_dpi(owner);
    int outer = webview::top_resize_strip::outer_extend_px(dpi);
    int inner = webview::top_resize_strip::inner_extend_px(dpi);
    int corner = webview::top_resize_strip::corner_inner_px(dpi);
    CHECK(stripRect.left == winRect.left && stripRect.right == winRect.right, "strip horizontal match");
    CHECK(stripRect.top == cTopLeft.y - outer && stripRect.bottom == cTopLeft.y + inner, "strip vertical match");
    CHECK(GetWindow(owner, GW_HWNDPREV) == strip, "strip immediately above owner");

    // 2. WM_MOUSEACTIVATE 绝不抢焦点。
    LRESULT ma = SendMessageW(strip, WM_MOUSEACTIVATE, reinterpret_cast<WPARAM>(owner), MAKELPARAM(HTCLIENT, WM_LBUTTONDOWN));
    CHECK(ma == MA_NOACTIVATE, "WM_MOUSEACTIVATE returns MA_NOACTIVATE");

    // 3. 命中检测：热区条客户端坐标转屏幕对应左角/中段/右角。
    POINT leftLocal{ (cTopLeft.x - stripRect.left) + 2, outer + 1 };
    POINT midLocal{ (stripRect.right - stripRect.left) / 2, outer + 1 };
    POINT rightLocal{ (cBottomRight.x - stripRect.left) - 2, outer + 1 };

    // 主窗口 WM_NCHITTEST 顶部内侧与正文区对比。
    LRESULT htOwnerLeft = SendMessageW(owner, WM_NCHITTEST, 0, MAKELPARAM(cTopLeft.x + 2, cTopLeft.y + 1));
    LRESULT htOwnerMid = SendMessageW(owner, WM_NCHITTEST, 0, MAKELPARAM((cTopLeft.x + cBottomRight.x) / 2, cTopLeft.y + 1));
    LRESULT htOwnerRight = SendMessageW(owner, WM_NCHITTEST, 0, MAKELPARAM(cBottomRight.x - 2, cTopLeft.y + 1));
    LRESULT htOwnerButtonZone = SendMessageW(owner, WM_NCHITTEST, 0, MAKELPARAM(cBottomRight.x - 20, cTopLeft.y + inner + 6));
    CHECK(htOwnerLeft == HTTOPLEFT, "owner top-left hit");
    CHECK(htOwnerMid == HTTOP, "owner top hit");
    CHECK(htOwnerRight == HTTOPRIGHT, "owner top-right hit");
    CHECK(htOwnerButtonZone == HTCLIENT, "owner button zone stays HTCLIENT");

    // 4. 左键按下和双击：验证转发 HTTOPLEFT / HTTOP / HTTOPRIGHT 与转发时先隐藏、结束后恢复显示。
    state.captureNcActions = true;
    SendMessageW(strip, WM_LBUTTONDOWN, MK_LBUTTON, MAKELPARAM(leftLocal.x, leftLocal.y));
    CHECK(state.lastNcMsg == WM_NCLBUTTONDOWN && state.lastNcWparam == HTTOPLEFT && !state.visibleDuringForward, "forward HTTOPLEFT");
    CHECK(IsWindowVisible(strip), "strip restored after left corner down");

    SendMessageW(strip, WM_LBUTTONDOWN, MK_LBUTTON, MAKELPARAM(midLocal.x, midLocal.y));
    CHECK(state.lastNcMsg == WM_NCLBUTTONDOWN && state.lastNcWparam == HTTOP && !state.visibleDuringForward, "forward HTTOP");
    CHECK(IsWindowVisible(strip), "strip restored after top down");

    SendMessageW(strip, WM_LBUTTONDOWN, MK_LBUTTON, MAKELPARAM(rightLocal.x, rightLocal.y));
    CHECK(state.lastNcMsg == WM_NCLBUTTONDOWN && state.lastNcWparam == HTTOPRIGHT && !state.visibleDuringForward, "forward HTTOPRIGHT");
    CHECK(IsWindowVisible(strip), "strip restored after right corner down");

    SendMessageW(strip, WM_LBUTTONDBLCLK, MK_LBUTTON, MAKELPARAM(midLocal.x, midLocal.y));
    CHECK(state.lastNcMsg == WM_NCLBUTTONDBLCLK && state.lastNcWparam == HTTOP && !state.visibleDuringForward, "forward dblclick HTTOP");
    CHECK(IsWindowVisible(strip), "strip restored after dblclick");

    // 4b. 验证非拦截模式下转发给 DefWindowProcW 进入并退出原生缩放循环后热区条恢复。
    state.captureNcActions = false;
    int beforeEnter = state.enterSizeMoveCount;
    int beforeExit = state.exitSizeMoveCount;
    SetTimer(owner, 99, 80, nullptr);
    SendMessageW(strip, WM_LBUTTONDOWN, MK_LBUTTON, MAKELPARAM(midLocal.x, midLocal.y));
    KillTimer(owner, 99);
    pump_messages(3);
    CHECK(state.enterSizeMoveCount > beforeEnter && state.exitSizeMoveCount > beforeExit, "native resize loop entered and exited");
    CHECK(IsWindowVisible(strip), "strip visible after native WM_NCLBUTTONDOWN path");

    // 5. 移动/改变窗口大小后热区条实时跟随；以及 WM_ENTERSIZEMOVE / WM_EXITSIZEMOVE。
    state.captureNcActions = false;
    SendMessageW(owner, WM_ENTERSIZEMOVE, 0, 0);
    CHECK(!IsWindowVisible(strip), "strip hidden during size-move");
    SetWindowPos(owner, nullptr, 150, 140, 920, 650, SWP_NOZORDER | SWP_NOACTIVATE);
    SendMessageW(owner, WM_EXITSIZEMOVE, 0, 0);
    pump_messages(3);
    CHECK(IsWindowVisible(strip), "strip visible after exit size-move");
    RECT newWin{}, newStrip{};
    GetWindowRect(owner, &newWin);
    GetWindowRect(strip, &newStrip);
    POINT newTopLeft{ 0, 0 };
    ClientToScreen(owner, &newTopLeft);
    CHECK(newStrip.left == newWin.left && newStrip.right == newWin.right
        && newStrip.top == newTopLeft.y - outer && newStrip.bottom == newTopLeft.y + inner, "strip tracks moved/resized window");

    // 6. 最大化隐藏、还原恢复。
    ShowWindow(owner, SW_MAXIMIZE);
    pump_messages(4);
    CHECK(!IsWindowVisible(strip), "strip hidden when maximized");
    ShowWindow(owner, SW_RESTORE);
    pump_messages(4);
    CHECK(IsWindowVisible(strip), "strip restored after unmaximize");

    // 7. 最小化隐藏、还原恢复。
    ShowWindow(owner, SW_MINIMIZE);
    pump_messages(4);
    CHECK(!IsWindowVisible(strip), "strip hidden when minimized");
    ShowWindow(owner, SW_RESTORE);
    pump_messages(4);
    CHECK(IsWindowVisible(strip), "strip restored after unminimize");

    // 8. 隐藏隐藏、显示恢复。
    ShowWindow(owner, SW_HIDE);
    pump_messages(3);
    CHECK(!IsWindowVisible(strip), "strip hidden when owner hidden");
    ShowWindow(owner, SW_SHOW);
    pump_messages(4);
    CHECK(IsWindowVisible(strip), "strip restored after owner show");

    // 9. 移除 WS_THICKFRAME（模拟 resizable=false 或全屏）隐藏，恢复后恢复。
    LONG_PTR noResizeStyle = GetWindowLongPtrW(owner, GWL_STYLE) & ~WS_THICKFRAME;
    SetWindowLongPtrW(owner, GWL_STYLE, noResizeStyle);
    SetWindowPos(owner, nullptr, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED);
    pump_messages(3);
    CHECK(!IsWindowVisible(strip), "strip hidden when not resizable");
    SetWindowLongPtrW(owner, GWL_STYLE, noResizeStyle | WS_THICKFRAME);
    SetWindowPos(owner, nullptr, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED);
    pump_messages(3);
    CHECK(IsWindowVisible(strip), "strip restored when resizable again");

    // 10. 打开 Owned 弹窗并置前，热区条位于弹窗之下、主窗之上。
    state.ownedPopup = CreateWindowW(L"STATIC", L"Popup", WS_POPUP | WS_CAPTION | WS_VISIBLE,
        200, 120, 300, 200, owner, nullptr, hInst, nullptr);
    CHECK(state.ownedPopup != nullptr, "create owned popup");
    SetWindowPos(state.ownedPopup, HWND_TOP, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE);
    state.strip.sync(owner);
    pump_messages(3);
    CHECK(GetWindow(owner, GW_HWNDPREV) == strip, "strip remains immediately above owner with popup");
    CHECK(GetWindow(strip, GW_HWNDPREV) == state.ownedPopup, "popup remains above strip");
    DestroyWindow(state.ownedPopup);
    state.ownedPopup = nullptr;

    // 11. 多显示器负坐标定位与顶边命中。
    SetWindowPos(owner, nullptr, -500, -200, 760, 520, SWP_NOZORDER | SWP_NOACTIVATE);
    state.strip.sync(owner);
    pump_messages(3);
    CHECK(IsWindowVisible(strip), "strip visible at negative coordinates");
    RECT negWin{}, negStrip{};
    GetWindowRect(owner, &negWin);
    GetWindowRect(strip, &negStrip);
    POINT negTopLeft{ 0, 0 };
    ClientToScreen(owner, &negTopLeft);
    CHECK(negStrip.left == negWin.left && negStrip.right == negWin.right
        && negStrip.top == negTopLeft.y - outer && negStrip.bottom == negTopLeft.y + inner, "strip tracks negative coordinates");
    LRESULT negHit = SendMessageW(owner, WM_NCHITTEST, 0, MAKELPARAM((negWin.left + negWin.right) / 2, negTopLeft.y + 1));
    CHECK(negHit == HTTOP, "owner top hit at negative coordinates");

    // 12. 置顶同步与取消。
    SetWindowPos(owner, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE);
    state.strip.sync(owner);
    pump_messages(3);
    CHECK((GetWindowLongPtrW(strip, GWL_EXSTYLE) & WS_EX_TOPMOST) != 0, "strip becomes topmost");
    SetWindowPos(owner, HWND_NOTOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE);
    state.strip.sync(owner);
    pump_messages(3);
    CHECK((GetWindowLongPtrW(strip, GWL_EXSTYLE) & WS_EX_TOPMOST) == 0, "strip drops topmost");

    // 12. 销毁主窗后热区条一并销毁。
    DestroyWindow(owner);
    pump_messages(4);
    CHECK(!IsWindow(strip), "strip destroyed with owner");

    std::printf("{\"passed\":true,\"dpi\":%u,\"outer\":%d,\"inner\":%d,\"corner\":%d,\"nc_count\":%d}\n",
        dpi, outer, inner, corner, state.ncCount);
    return true;
}

int main() {
    return run_probe() ? 0 : 1;
}
'''


def find_vs_devcmd() -> str:
    for root in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles")):
        if not root:
            continue
        vswhere = Path(root) / "Microsoft Visual Studio" / "Installer" / "vswhere.exe"
        if vswhere.is_file():
            install = subprocess.check_output(
                [
                    str(vswhere),
                    "-latest",
                    "-products",
                    "*",
                    "-requires",
                    "Microsoft.VisualStudio.Component.VC.Tools.x86.x64",
                    "-property",
                    "installationPath",
                ],
                text=True,
                encoding="utf-8",
            ).strip().splitlines()[-1]
            devcmd = Path(install) / "Common7" / "Tools" / "vsdevcmd.bat"
            if devcmd.is_file():
                return str(devcmd)
    raise FileNotFoundError("未找到 vsdevcmd.bat")


def run_in_isolated_desktop(exe: Path, work: Path) -> tuple[int, str, str]:
    user32 = C.WinDLL("user32", use_last_error=True)
    kernel32 = C.WinDLL("kernel32", use_last_error=True)

    desktop_access = 0x0001 | 0x0002 | 0x0040 | 0x0080
    desktop_name = "DLCV_top_resize_" + secrets.token_hex(6)
    user32.CreateDesktopW.argtypes = [W.LPCWSTR, C.c_void_p, C.c_void_p, W.DWORD, W.DWORD, C.c_void_p]
    user32.CreateDesktopW.restype = C.c_void_p
    user32.CloseDesktop.argtypes = [C.c_void_p]
    user32.CloseDesktop.restype = W.BOOL
    desktop = user32.CreateDesktopW(desktop_name, None, None, 0, desktop_access, None)
    if not desktop:
        raise C.WinError(C.get_last_error())

    class SECURITY_ATTRIBUTES(C.Structure):
        _fields_ = [("nLength", W.DWORD), ("lpSecurityDescriptor", C.c_void_p), ("bInheritHandle", W.BOOL)]

    class STARTUPINFOW(C.Structure):
        _fields_ = [
            ("cb", W.DWORD), ("lpReserved", W.LPWSTR), ("lpDesktop", W.LPWSTR),
            ("lpTitle", W.LPWSTR), ("dwX", W.DWORD), ("dwY", W.DWORD),
            ("dwXSize", W.DWORD), ("dwYSize", W.DWORD), ("dwXCountChars", W.DWORD),
            ("dwYCountChars", W.DWORD), ("dwFillAttribute", W.DWORD),
            ("dwFlags", W.DWORD), ("wShowWindow", W.WORD), ("cbReserved2", W.WORD),
            ("lpReserved2", C.c_void_p), ("hStdInput", W.HANDLE),
            ("hStdOutput", W.HANDLE), ("hStdError", W.HANDLE),
        ]

    class PROCESS_INFORMATION(C.Structure):
        _fields_ = [
            ("hProcess", W.HANDLE), ("hThread", W.HANDLE),
            ("dwProcessId", W.DWORD), ("dwThreadId", W.DWORD),
        ]

    kernel32.CreateFileW.argtypes = [W.LPCWSTR, W.DWORD, W.DWORD, C.POINTER(SECURITY_ATTRIBUTES), W.DWORD, W.DWORD, W.HANDLE]
    kernel32.CreateFileW.restype = W.HANDLE
    kernel32.CreateProcessW.argtypes = [
        W.LPCWSTR, W.LPWSTR, C.c_void_p, C.c_void_p, W.BOOL, W.DWORD,
        C.c_void_p, W.LPCWSTR, C.POINTER(STARTUPINFOW), C.POINTER(PROCESS_INFORMATION),
    ]
    kernel32.CreateProcessW.restype = W.BOOL
    kernel32.WaitForSingleObject.argtypes = [W.HANDLE, W.DWORD]
    kernel32.WaitForSingleObject.restype = W.DWORD
    kernel32.GetExitCodeProcess.argtypes = [W.HANDLE, C.POINTER(W.DWORD)]
    kernel32.GetExitCodeProcess.restype = W.BOOL
    kernel32.TerminateProcess.argtypes = [W.HANDLE, W.UINT]
    kernel32.TerminateProcess.restype = W.BOOL
    kernel32.CloseHandle.argtypes = [W.HANDLE]
    kernel32.CloseHandle.restype = W.BOOL

    stdout_path = work / "probe_stdout.txt"
    stderr_path = work / "probe_stderr.txt"
    sa = SECURITY_ATTRIBUTES(C.sizeof(SECURITY_ATTRIBUTES), None, True)
    generic_write = 0x40000000
    create_always = 2
    file_share_rw = 0x00000003
    h_out = kernel32.CreateFileW(str(stdout_path), generic_write, file_share_rw, C.byref(sa), create_always, 0x80, None)
    h_err = kernel32.CreateFileW(str(stderr_path), generic_write, file_share_rw, C.byref(sa), create_always, 0x80, None)
    pi = PROCESS_INFORMATION()
    try:
        si = STARTUPINFOW()
        si.cb = C.sizeof(STARTUPINFOW)
        si.lpDesktop = desktop_name
        si.dwFlags = 0x00000100  # STARTF_USESTDHANDLES
        si.hStdOutput = h_out
        si.hStdError = h_err
        cmd = C.create_unicode_buffer(f'"{exe}"')
        ok = kernel32.CreateProcessW(
            None, cmd, None, None, True, subprocess.CREATE_NO_WINDOW,
            None, str(work), C.byref(si), C.byref(pi),
        )
        if not ok:
            raise C.WinError(C.get_last_error())
        kernel32.CloseHandle(h_out); h_out = None
        kernel32.CloseHandle(h_err); h_err = None
        wait_res = kernel32.WaitForSingleObject(pi.hProcess, 15000)
        if wait_res != 0:
            kernel32.TerminateProcess(pi.hProcess, 1)
            kernel32.WaitForSingleObject(pi.hProcess, 5000)
            out_txt = stdout_path.read_text(encoding="utf-8", errors="replace") if stdout_path.exists() else ""
            err_txt = stderr_path.read_text(encoding="utf-8", errors="replace") if stderr_path.exists() else ""
            raise TimeoutError(f"隔离探针超时未退出\nstdout:\n{out_txt}\nstderr:\n{err_txt}")
        exit_code = W.DWORD(1)
        kernel32.GetExitCodeProcess(pi.hProcess, C.byref(exit_code))
        return (
            int(exit_code.value),
            stdout_path.read_text(encoding="utf-8", errors="replace"),
            stderr_path.read_text(encoding="utf-8", errors="replace"),
        )
    finally:
        if pi.hThread:
            kernel32.CloseHandle(pi.hThread)
        if pi.hProcess:
            kernel32.CloseHandle(pi.hProcess)
        if h_out:
            kernel32.CloseHandle(h_out)
        if h_err:
            kernel32.CloseHandle(h_err)
        user32.CloseDesktop(desktop)


class TopResizeBorderStaticTests(unittest.TestCase):
    def test_webview_integrates_top_resize_strip_without_breaking_existing_hooks(self):
        self.assertIn('#include "top_resize_strip.h"', WEBVIEW_HEADER)
        self.assertIn("sz->rgrc[0].top += 0;", WEBVIEW_HEADER)
        self.assertIn("put_IsNonClientRegionSupportEnabled(TRUE)", WEBVIEW_HEADER)
        for fragment in (
            "top_resize_strip m_topResizeStrip;",
            "m_topResizeStrip.attach(m_window);",
            "m_topResizeStrip.sync(m_window);",
            "case WM_NCHITTEST:",
            "w->m_topResizeStrip.hit_test_owner(hwnd, pt)",
            "case WM_WINDOWPOSCHANGED:",
            "case WM_ENTERSIZEMOVE:",
            "case WM_EXITSIZEMOVE:",
            "case WM_STYLECHANGED:",
            "case WM_DPICHANGED:",
            "w->m_topResizeStrip.destroy();",
        ):
            self.assertIn(fragment, WEBVIEW_HEADER)

    def test_strip_uses_non_activating_layered_owned_window(self):
        self.assertIn("WS_EX_LAYERED | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE", STRIP_HEADER)
        self.assertIn("return MA_NOACTIVATE;", STRIP_HEADER)
        self.assertIn("SetLayeredWindowAttributes(stripHwnd, 0, 1, LWA_ALPHA);", STRIP_HEADER)


@unittest.skipUnless(sys.platform == "win32", "Windows only")
class TopResizeBorderDesktopTests(unittest.TestCase):
    def test_isolated_desktop_win32_top_resize_lifecycle(self):
        devcmd = find_vs_devcmd()
        include_dir = ROOT / "lib" / "webview"
        with tempfile.TemporaryDirectory(prefix="neu-top-resize-", ignore_cleanup_errors=True) as tmp:
            work = Path(tmp)
            cpp_path = work / "probe.cpp"
            exe_path = work / "probe.exe"
            cpp_path.write_text(PROBE_CPP, encoding="utf-8")
            compile_cmd = (
                f'call "{devcmd}" -host_arch=x64 -arch=x64 && '
                f'cl /nologo /std:c++17 /utf-8 /EHsc /DUNICODE /D_UNICODE /I "{include_dir}" "{cpp_path}" '
                f'/Fe:"{exe_path}" /Fo:"{work / "probe.obj"}"'
            )
            compiled = subprocess.run(
                compile_cmd,
                cwd=str(work),
                shell=True,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=120,
            )
            self.assertEqual(compiled.returncode, 0, msg=compiled.stdout + "\n" + compiled.stderr)

            rc, out, err = run_in_isolated_desktop(exe_path, work)
            self.assertEqual(rc, 0, msg=out + "\n" + err)
            payload = json.loads(out.strip().splitlines()[-1])
            self.assertTrue(payload.get("passed"), msg=out)
            self.assertEqual(payload.get("nc_count"), 5)


if __name__ == "__main__":
    unittest.main()
