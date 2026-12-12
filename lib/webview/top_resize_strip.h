#pragma once

#include <algorithm>
#include <windows.h>
#include <windowsx.h>
#include <dwmapi.h>

namespace webview {

// 为无边框窗口提供透明的顶部（含左上、右上角）原生缩放热区，不遮挡标题栏按钮。
class top_resize_strip {
public:
    void attach(HWND owner) {
        if (!owner || !IsWindow(owner) || strip != nullptr) return;
        ownerHwnd = owner;
        HINSTANCE inst = GetModuleHandleW(nullptr);
        static const ATOM cls = [inst]() -> ATOM {
            WNDCLASSEXW wc{};
            wc.cbSize = sizeof(wc);
            wc.style = CS_DBLCLKS;
            wc.lpfnWndProc = wnd_proc;
            wc.hInstance = inst;
            wc.hbrBackground = static_cast<HBRUSH>(GetStockObject(BLACK_BRUSH));
            wc.lpszClassName = L"NeutralinoTopResizeStrip";
            return RegisterClassExW(&wc);
        }();
        if (!cls) return;
        strip = CreateWindowExW(WS_EX_LAYERED | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE,
            L"NeutralinoTopResizeStrip", L"", WS_POPUP, 0, 0, 0, 0, owner, nullptr, inst, this);
        if (!strip) return;
        SetLayeredWindowAttributes(strip, 0, 1, LWA_ALPHA);
        DWMNCRENDERINGPOLICY ncrp = DWMNCRP_DISABLED;
        DwmSetWindowAttribute(strip, DWMWA_NCRENDERING_POLICY, &ncrp, sizeof(ncrp));
        BOOL noTrans = TRUE;
        DwmSetWindowAttribute(strip, DWMWA_TRANSITIONS_FORCEDISABLED, &noTrans, sizeof(noTrans));
        DWORD noRound = 1; // DWMWCP_DONOTROUND
        DwmSetWindowAttribute(strip, 33, &noRound, sizeof(noRound));
    }

    void sync(HWND owner) {
        if (!strip || !IsWindow(strip) || syncing) return;
        struct guard { bool& f; guard(bool& v) : f(v) { f = true; } ~guard() { f = false; } } lock(syncing);
        RECT wr{}, cr{};
        POINT ctl{ 0, 0 };
        if (!ready(owner, &wr, &cr) || !ClientToScreen(owner, &ctl)) {
            if (IsWindowVisible(strip)) ShowWindow(strip, SW_HIDE);
            return;
        }
        UINT dpi = dpi_of(owner);
        RECT target{ wr.left, ctl.y - px(dpi, 4), wr.right, ctl.y + px(dpi, 3) };
        bool ownerTop = (GetWindowLongPtrW(owner, GWL_EXSTYLE) & WS_EX_TOPMOST) != 0;
        if (ownerTop != ((GetWindowLongPtrW(strip, GWL_EXSTYLE) & WS_EX_TOPMOST) != 0)) {
            SetWindowPos(strip, ownerTop ? HWND_TOPMOST : HWND_NOTOPMOST, 0, 0, 0, 0,
                SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE);
        }
        HWND prev = GetWindow(owner, GW_HWNDPREV);
        bool zOk = (prev == strip), vis = IsWindowVisible(strip) != FALSE;
        RECT cur{};
        if (vis && zOk && GetWindowRect(strip, &cur) && EqualRect(&cur, &target)) return;
        HWND after = zOk ? nullptr : (prev ? prev : (ownerTop ? HWND_TOPMOST : HWND_TOP));
        UINT flags = SWP_NOACTIVATE | (vis ? 0u : SWP_SHOWWINDOW) | (zOk ? SWP_NOZORDER : 0u);
        SetWindowPos(strip, after, target.left, target.top, target.right - target.left, target.bottom - target.top, flags);
    }

    void set_paused(bool value, HWND owner = nullptr) {
        paused = value;
        if (paused) {
            if (strip && IsWindow(strip) && IsWindowVisible(strip)) ShowWindow(strip, SW_HIDE);
        } else {
            sync(owner);
        }
    }

    void destroy() {
        if (strip && IsWindow(strip)) DestroyWindow(strip);
        strip = nullptr;
        ownerHwnd = nullptr;
    }

    HWND handle() const { return strip; }

private:
    static UINT dpi_of(HWND hwnd) {
        UINT dpi = GetDpiForWindow(hwnd);
        return dpi > 0 ? dpi : 96;
    }
    static int px(UINT dpi, int dp) { return std::max<int>(dp, MulDiv(dp, static_cast<int>(dpi), 96)); }

    bool ready(HWND owner, RECT* wr = nullptr, RECT* cr = nullptr) const {
        if (paused || !owner || !IsWindow(owner) || !IsWindowVisible(owner) || IsIconic(owner) || IsZoomed(owner)) return false;
        if ((GetWindowLongPtrW(owner, GWL_STYLE) & WS_THICKFRAME) == 0) return false;
        RECT w{}, c{};
        if (!GetWindowRect(owner, &w) || w.right <= w.left || w.bottom <= w.top || w.left >= 999999) return false;
        if (!GetClientRect(owner, &c) || c.right <= c.left || c.bottom <= c.top) return false;
        if (wr) *wr = w;
        if (cr) *cr = c;
        return true;
    }

    LRESULT hit_at(POINT pt) const {
        RECT cr{};
        if (!ownerHwnd || !GetClientRect(ownerHwnd, &cr)) return HTTOP;
        POINT ctl{ 0, 0 }, cbr{ cr.right, cr.bottom };
        if (!ClientToScreen(ownerHwnd, &ctl) || !ClientToScreen(ownerHwnd, &cbr)) return HTTOP;
        int corner = px(dpi_of(ownerHwnd), 8);
        return pt.x < ctl.x + corner ? HTTOPLEFT : (pt.x >= cbr.x - corner ? HTTOPRIGHT : HTTOP);
    }

    void forward(UINT msg, LRESULT hit, POINT pt) {
        if (!ready(ownerHwnd)) {
            if (strip && IsWindowVisible(strip)) ShowWindow(strip, SW_HIDE);
            return;
        }
        if (GetForegroundWindow() != ownerHwnd) SetForegroundWindow(ownerHwnd);
        if (IsWindowVisible(strip)) ShowWindow(strip, SW_HIDE);
        ReleaseCapture();
        SendMessageW(ownerHwnd, msg, static_cast<WPARAM>(hit), MAKELPARAM(pt.x, pt.y));
        sync(ownerHwnd);
    }

    static LRESULT CALLBACK wnd_proc(HWND hwnd, UINT msg, WPARAM wp, LPARAM lp) {
        auto* self = reinterpret_cast<top_resize_strip*>(GetWindowLongPtrW(hwnd, GWLP_USERDATA));
        if (msg == WM_NCCREATE) {
            self = static_cast<top_resize_strip*>(reinterpret_cast<CREATESTRUCTW*>(lp)->lpCreateParams);
            SetWindowLongPtrW(hwnd, GWLP_USERDATA, reinterpret_cast<LONG_PTR>(self));
            return TRUE;
        }
        if (!self) return DefWindowProcW(hwnd, msg, wp, lp);
        switch (msg) {
        case WM_MOUSEACTIVATE: return MA_NOACTIVATE;
        case WM_SETCURSOR: {
            POINT pt{};
            GetCursorPos(&pt);
            LRESULT hit = self->hit_at(pt);
            WORD id = hit == HTTOPLEFT ? 32642 : (hit == HTTOPRIGHT ? 32643 : 32645);
            SetCursor(LoadCursorW(nullptr, MAKEINTRESOURCEW(id)));
            return TRUE;
        }
        case WM_LBUTTONDOWN:
        case WM_LBUTTONDBLCLK: {
            POINT pt{ GET_X_LPARAM(lp), GET_Y_LPARAM(lp) };
            ClientToScreen(hwnd, &pt);
            LRESULT hit = self->hit_at(pt);
            if (msg == WM_LBUTTONDOWN) self->forward(WM_NCLBUTTONDOWN, hit, pt);
            else if (hit == HTTOP) self->forward(WM_NCLBUTTONDBLCLK, HTTOP, pt);
            return 0;
        }
        case WM_ERASEBKGND: return 1;
        case WM_PAINT: { PAINTSTRUCT ps{}; BeginPaint(hwnd, &ps); EndPaint(hwnd, &ps); return 0; }
        case WM_NCDESTROY:
            SetWindowLongPtrW(hwnd, GWLP_USERDATA, 0);
            self->strip = nullptr;
            self->ownerHwnd = nullptr;
            break;
        }
        return DefWindowProcW(hwnd, msg, wp, lp);
    }

    HWND ownerHwnd = nullptr;
    HWND strip = nullptr;
    bool paused = false;
    bool syncing = false;
};

} // namespace webview
