#pragma once

#include <algorithm>
#include <windows.h>
#include <windowsx.h>
#include <dwmapi.h>

namespace webview {

// 为无边框窗口提供顶部（含左上、右上角）原生缩放热区条，不遮挡标题栏按钮。
class top_resize_strip {
public:
    static UINT get_dpi(HWND hwnd) {
        UINT dpi = GetDpiForWindow(hwnd);
        return dpi > 0 ? dpi : 96;
    }

    static int outer_extend_px(UINT dpi) {
        return std::max<int>(4, MulDiv(4, static_cast<int>(dpi), 96));
    }

    static int inner_extend_px(UINT dpi) {
        return std::max<int>(3, MulDiv(3, static_cast<int>(dpi), 96));
    }

    static int corner_inner_px(UINT dpi) {
        return std::max<int>(8, MulDiv(8, static_cast<int>(dpi), 96));
    }

    static RECT compute_strip_rect(const RECT& winRect, POINT clientTopLeft, UINT dpi) {
        RECT r;
        r.left = winRect.left;
        r.top = clientTopLeft.y - outer_extend_px(dpi);
        r.right = winRect.right;
        r.bottom = clientTopLeft.y + inner_extend_px(dpi);
        return r;
    }

    static LRESULT hit_test_x(LONG screenX, POINT clientTopLeft, POINT clientBottomRight, UINT dpi) {
        int corner = corner_inner_px(dpi);
        if (screenX < clientTopLeft.x + corner) {
            return HTTOPLEFT;
        }
        if (screenX >= clientBottomRight.x - corner) {
            return HTTOPRIGHT;
        }
        return HTTOP;
    }

    static bool is_resizable_normal(HWND owner, RECT* outWinRect = nullptr, RECT* outClientRect = nullptr) {
        if (!owner || !IsWindow(owner) || !IsWindowVisible(owner) || IsIconic(owner) || IsZoomed(owner)) {
            return false;
        }
        LONG_PTR style = GetWindowLongPtrW(owner, GWL_STYLE);
        if ((style & WS_THICKFRAME) == 0) {
            return false;
        }
        RECT winRect{};
        if (!GetWindowRect(owner, &winRect)) {
            return false;
        }
        // 跳过初始创建时坐标为 99999999 的假隐藏窗口，同时兼容多屏负坐标。
        if (winRect.right <= winRect.left || winRect.bottom <= winRect.top || winRect.left >= 999999) {
            return false;
        }
        RECT clientRect{};
        if (!GetClientRect(owner, &clientRect) || clientRect.right <= clientRect.left || clientRect.bottom <= clientRect.top) {
            return false;
        }
        if (outWinRect) {
            *outWinRect = winRect;
        }
        if (outClientRect) {
            *outClientRect = clientRect;
        }
        return true;
    }

    LRESULT hit_test_owner(HWND owner, POINT screenPt) const {
        if (inSizeMove) {
            return HTNOWHERE;
        }
        RECT winRect{};
        RECT clientRect{};
        if (!is_resizable_normal(owner, &winRect, &clientRect)) {
            return HTNOWHERE;
        }
        POINT clientTopLeft{ 0, 0 };
        POINT clientBottomRight{ clientRect.right, clientRect.bottom };
        if (!ClientToScreen(owner, &clientTopLeft) || !ClientToScreen(owner, &clientBottomRight)) {
            return HTNOWHERE;
        }
        UINT dpi = get_dpi(owner);
        if (screenPt.y >= clientTopLeft.y && screenPt.y < clientTopLeft.y + inner_extend_px(dpi)
            && screenPt.x >= winRect.left && screenPt.x < winRect.right) {
            return hit_test_x(screenPt.x, clientTopLeft, clientBottomRight, dpi);
        }
        return HTNOWHERE;
    }

    void attach(HWND owner) {
        if (!owner || !IsWindow(owner) || stripHwnd != nullptr) {
            return;
        }
        ownerHwnd = owner;
        HINSTANCE hInstance = GetModuleHandleW(nullptr);
        static const ATOM stripClass = [hInstance]() -> ATOM {
            WNDCLASSEXW wc{};
            wc.cbSize = sizeof(wc);
            wc.style = CS_DBLCLKS;
            wc.lpfnWndProc = strip_wnd_proc;
            wc.hInstance = hInstance;
            wc.hbrBackground = static_cast<HBRUSH>(GetStockObject(BLACK_BRUSH));
            wc.lpszClassName = L"NeutralinoTopResizeStrip";
            return RegisterClassExW(&wc);
        }();
        if (!stripClass) {
            return;
        }
        stripHwnd = CreateWindowExW(
            WS_EX_LAYERED | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE,
            L"NeutralinoTopResizeStrip",
            L"",
            WS_POPUP,
            0, 0, 0, 0,
            owner,
            nullptr,
            hInstance,
            this);
        if (!stripHwnd) {
            return;
        }
        SetLayeredWindowAttributes(stripHwnd, 0, 1, LWA_ALPHA);
        DWMNCRENDERINGPOLICY ncrp = DWMNCRP_DISABLED;
        DwmSetWindowAttribute(stripHwnd, DWMWA_NCRENDERING_POLICY, &ncrp, sizeof(ncrp));
        BOOL disableTransitions = TRUE;
        DwmSetWindowAttribute(stripHwnd, DWMWA_TRANSITIONS_FORCEDISABLED, &disableTransitions, sizeof(disableTransitions));
        DWORD cornerPref = 1; // DWMWCP_DONOTROUND
        DwmSetWindowAttribute(stripHwnd, 33, &cornerPref, sizeof(cornerPref));
    }

    void sync(HWND owner) {
        if (!stripHwnd || !IsWindow(stripHwnd) || syncing) {
            return;
        }
        sync_guard guard(syncing);
        if (!should_show(owner)) {
            if (IsWindowVisible(stripHwnd)) {
                ShowWindow(stripHwnd, SW_HIDE);
            }
            return;
        }
        RECT winRect{};
        RECT clientRect{};
        if (!is_resizable_normal(owner, &winRect, &clientRect)) {
            return;
        }
        POINT clientTopLeft{ 0, 0 };
        if (!ClientToScreen(owner, &clientTopLeft)) {
            return;
        }
        RECT target = compute_strip_rect(winRect, clientTopLeft, get_dpi(owner));
        bool ownerTopMost = (GetWindowLongPtrW(owner, GWL_EXSTYLE) & WS_EX_TOPMOST) != 0;
        bool stripTopMost = (GetWindowLongPtrW(stripHwnd, GWL_EXSTYLE) & WS_EX_TOPMOST) != 0;
        if (stripTopMost != ownerTopMost) {
            SetWindowPos(stripHwnd, ownerTopMost ? HWND_TOPMOST : HWND_NOTOPMOST,
                0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE);
        }

        HWND prev = GetWindow(owner, GW_HWNDPREV);
        bool needZOrder = (prev != stripHwnd);
        HWND insertAfter = nullptr;
        if (needZOrder) {
            insertAfter = (prev != nullptr) ? prev : (ownerTopMost ? HWND_TOPMOST : HWND_TOP);
        }

        RECT curRect{};
        bool wasVisible = IsWindowVisible(stripHwnd) != FALSE;
        bool sameRect = wasVisible && GetWindowRect(stripHwnd, &curRect)
            && EqualRect(&curRect, &target);
        if (sameRect && !needZOrder) {
            return;
        }

        UINT flags = SWP_NOACTIVATE;
        if (!wasVisible) {
            flags |= SWP_SHOWWINDOW;
        }
        if (!needZOrder) {
            flags |= SWP_NOZORDER;
        }
        SetWindowPos(stripHwnd, insertAfter,
            target.left, target.top,
            target.right - target.left, target.bottom - target.top,
            flags);
    }

    void on_enter_size_move() {
        inSizeMove = true;
        hide();
    }

    void on_exit_size_move(HWND owner) {
        inSizeMove = false;
        sync(owner);
    }

    void destroy() {
        if (stripHwnd && IsWindow(stripHwnd)) {
            DestroyWindow(stripHwnd);
        }
        stripHwnd = nullptr;
        ownerHwnd = nullptr;
    }

    HWND handle() const {
        return stripHwnd;
    }

private:
    struct sync_guard {
        bool& flag;
        explicit sync_guard(bool& f) : flag(f) { flag = true; }
        ~sync_guard() { flag = false; }
    };

    bool should_show(HWND owner) const {
        return !inSizeMove && is_resizable_normal(owner);
    }

    void hide() {
        if (stripHwnd && IsWindow(stripHwnd) && IsWindowVisible(stripHwnd)) {
            ShowWindow(stripHwnd, SW_HIDE);
        }
    }

    LRESULT compute_hit_at_screen_point(POINT pt) const {
        RECT clientRect{};
        if (!ownerHwnd || !GetClientRect(ownerHwnd, &clientRect)) {
            return HTTOP;
        }
        POINT clientTopLeft{ 0, 0 };
        POINT clientBottomRight{ clientRect.right, clientRect.bottom };
        if (!ClientToScreen(ownerHwnd, &clientTopLeft) || !ClientToScreen(ownerHwnd, &clientBottomRight)) {
            return HTTOP;
        }
        return hit_test_x(pt.x, clientTopLeft, clientBottomRight, get_dpi(ownerHwnd));
    }

    static POINT client_lparam_to_screen(HWND hwnd, LPARAM lp) {
        POINT pt{ GET_X_LPARAM(lp), GET_Y_LPARAM(lp) };
        ClientToScreen(hwnd, &pt);
        return pt;
    }

    void forward_non_client_action(UINT msg, LRESULT hit, POINT pt) {
        if (!should_show(ownerHwnd)) {
            hide();
            return;
        }
        if (GetForegroundWindow() != ownerHwnd) {
            SetForegroundWindow(ownerHwnd);
        }
        hide();
        ReleaseCapture();
        SendMessageW(ownerHwnd, msg, static_cast<WPARAM>(hit), MAKELPARAM(pt.x, pt.y));
        sync(ownerHwnd);
    }

    static LRESULT CALLBACK strip_wnd_proc(HWND hwnd, UINT msg, WPARAM wp, LPARAM lp) {
        top_resize_strip* self = reinterpret_cast<top_resize_strip*>(GetWindowLongPtrW(hwnd, GWLP_USERDATA));
        if (msg == WM_NCCREATE) {
            auto* cs = reinterpret_cast<CREATESTRUCTW*>(lp);
            self = static_cast<top_resize_strip*>(cs->lpCreateParams);
            SetWindowLongPtrW(hwnd, GWLP_USERDATA, reinterpret_cast<LONG_PTR>(self));
            return TRUE;
        }
        if (!self) {
            return DefWindowProcW(hwnd, msg, wp, lp);
        }
        switch (msg) {
        case WM_MOUSEACTIVATE:
            return MA_NOACTIVATE;
        case WM_SETCURSOR: {
            POINT pt{};
            GetCursorPos(&pt);
            LRESULT hit = self->compute_hit_at_screen_point(pt);
            WORD cursorRes = 32645; // IDC_SIZENS
            if (hit == HTTOPLEFT) {
                cursorRes = 32642; // IDC_SIZENWSE
            } else if (hit == HTTOPRIGHT) {
                cursorRes = 32643; // IDC_SIZENESW
            }
            SetCursor(LoadCursorW(nullptr, MAKEINTRESOURCEW(cursorRes)));
            return TRUE;
        }
        case WM_LBUTTONDOWN: {
            POINT pt = client_lparam_to_screen(hwnd, lp);
            LRESULT hit = self->compute_hit_at_screen_point(pt);
            self->forward_non_client_action(WM_NCLBUTTONDOWN, hit, pt);
            return 0;
        }
        case WM_LBUTTONDBLCLK: {
            POINT pt = client_lparam_to_screen(hwnd, lp);
            LRESULT hit = self->compute_hit_at_screen_point(pt);
            if (hit == HTTOP) {
                self->forward_non_client_action(WM_NCLBUTTONDBLCLK, HTTOP, pt);
            }
            return 0;
        }
        case WM_ERASEBKGND:
            return 1;
        case WM_PAINT: {
            PAINTSTRUCT ps{};
            BeginPaint(hwnd, &ps);
            EndPaint(hwnd, &ps);
            return 0;
        }
        case WM_NCDESTROY:
            SetWindowLongPtrW(hwnd, GWLP_USERDATA, 0);
            self->stripHwnd = nullptr;
            self->ownerHwnd = nullptr;
            break;
        }
        return DefWindowProcW(hwnd, msg, wp, lp);
    }

    HWND ownerHwnd = nullptr;
    HWND stripHwnd = nullptr;
    bool inSizeMove = false;
    bool syncing = false;
};

} // namespace webview
