import SwiftUI
import WebKit

/// Holds the WKWebView and performs synthetic taps inside the loaded page.
final class WebModel: NSObject, ObservableObject, WKNavigationDelegate {
    let webView: WKWebView
    @Published var isLoading = false

    /// Dispatches touch/pointer/mouse/click events at normalized points
    /// (fractions of the visible viewport), so it works with any zoom level.
    private static let tapScript = """
    window.__acTap = function (pts) {
      var vv = window.visualViewport || { offsetLeft: 0, offsetTop: 0, width: window.innerWidth, height: window.innerHeight };
      for (var i = 0; i < pts.length; i++) {
        var x = vv.offsetLeft + pts[i][0] * vv.width;
        var y = vv.offsetTop + pts[i][1] * vv.height;
        var el = document.elementFromPoint(x, y);
        if (!el) continue;
        var base = { bubbles: true, cancelable: true, composed: true, view: window, clientX: x, clientY: y, screenX: x, screenY: y, button: 0 };
        try {
          var t = new Touch({ identifier: Date.now() + i, target: el, clientX: x, clientY: y, pageX: x + window.scrollX, pageY: y + window.scrollY });
          el.dispatchEvent(new TouchEvent('touchstart', { bubbles: true, cancelable: true, composed: true, touches: [t], targetTouches: [t], changedTouches: [t] }));
          el.dispatchEvent(new TouchEvent('touchend', { bubbles: true, cancelable: true, composed: true, touches: [], targetTouches: [], changedTouches: [t] }));
        } catch (e) {}
        var p = Object.assign({ pointerId: 1, isPrimary: true, pointerType: 'touch' }, base);
        try { el.dispatchEvent(new PointerEvent('pointerdown', Object.assign({ buttons: 1 }, p))); } catch (e) {}
        el.dispatchEvent(new MouseEvent('mousedown', Object.assign({ buttons: 1 }, base)));
        try { el.dispatchEvent(new PointerEvent('pointerup', p)); } catch (e) {}
        el.dispatchEvent(new MouseEvent('mouseup', base));
        if (typeof el.click === 'function') { el.click(); } else { el.dispatchEvent(new MouseEvent('click', base)); }
      }
    };
    """

    override init() {
        let cfg = WKWebViewConfiguration()
        cfg.allowsInlineMediaPlayback = true
        cfg.mediaTypesRequiringUserActionForPlayback = []
        cfg.userContentController.addUserScript(
            WKUserScript(source: Self.tapScript, injectionTime: .atDocumentStart, forMainFrameOnly: true)
        )
        webView = WKWebView(frame: .zero, configuration: cfg)
        super.init()
        webView.navigationDelegate = self
        webView.allowsBackForwardNavigationGestures = true
    }

    func load(_ text: String) {
        var s = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !s.isEmpty else { return }
        if !s.contains("://") {
            if s.contains(".") && !s.contains(" ") {
                s = "https://" + s
            } else {
                let q = s.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) ?? s
                s = "https://www.google.com/search?q=" + q
            }
        }
        if let url = URL(string: s) {
            webView.load(URLRequest(url: url))
        }
    }

    func tap(_ points: [TapPoint]) {
        guard !points.isEmpty else { return }
        let arr = points.map { "[\($0.fx),\($0.fy)]" }.joined(separator: ",")
        let js = "(function(){ if (!window.__acTap) { \(Self.tapScript) } window.__acTap([\(arr)]); })();"
        webView.evaluateJavaScript(js, completionHandler: nil)
    }

    // MARK: WKNavigationDelegate
    func webView(_ webView: WKWebView, didStartProvisionalNavigation navigation: WKNavigation!) { isLoading = true }
    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) { isLoading = false }
    func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) { isLoading = false }
    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) { isLoading = false }
}

struct WebViewContainer: UIViewRepresentable {
    let webView: WKWebView
    func makeUIView(context: Context) -> WKWebView { webView }
    func updateUIView(_ uiView: WKWebView, context: Context) {}
}
