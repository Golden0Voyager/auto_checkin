// wkclaim.swift — 用系统 WKWebView 跑官方领取链路（单发，CLI）。
//
// 参考社区实现 mickeu/raccoon-gateway 的 WBClaimRunner：
// 在 xiaohuanxiong.com 页面上下文里加载官方 AliyunCaptcha SDK，
// prepare 拿 claim_token 后触发验证，无感放行时回调直接给出 captcha_param，
// 随即提交领取。滑块弹不弹取决于阿里云对当前环境的判定；
// 不回调（本机实测 Playwright Chromium 即如此）就超时退出，由上层回落人工。
//
// 用法：RACCOON_STATE=.raccoon_probe_state.json ./wkclaim [超时秒，默认130]
// 输出：一行 JSON {state, points, msg}；state=granted/manual/failed。

import AppKit
import WebKit
import Foundation

let args = CommandLine.arguments
let timeoutSeconds = args.count > 1 ? (Double(args[1]) ?? 130) : 130.0
let statePath = ProcessInfo.processInfo.environment["RACCOON_STATE"]
    ?? ".raccoon_probe_state.json"

func readToken() -> String? {
    guard let data = try? Data(contentsOf: URL(fileURLWithPath: statePath)),
          let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
          let tok = obj["access_token"] as? String, !tok.isEmpty else { return nil }
    return tok
}

guard let token = readToken() else {
    print("{\"state\":\"failed\",\"points\":0,\"msg\":\"无法读取 access_token\"}")
    exit(2)
}

let claimJS = """
(function(){
 if(window.__wbStarted) return window.__wbState||'running';
 window.__wbStarted=1;
 var S=function(s){window.__wbState=s;};
 var TK='__WB_TOKEN__';
 var H={'Content-Type':'application/json','Authorization':'Bearer '+TK};
 S('sdk');
 (async function(){
  try{
   if(!window.initAliyunCaptcha){
    await new Promise(function(res,rej){var s=document.createElement('script');
     s.src='https://o.alicdn.com/captcha-frontend/aliyunCaptcha/AliyunCaptcha.js';
     s.onload=res;s.onerror=function(){rej(new Error('sdk-load'));};document.head.appendChild(s);});
   }
   S('prepare');
   var p=await fetch('/api/web/points/v2/daily-claim/prepare',{method:'POST',credentials:'include',
    headers:H,body:'{}'}).then(function(r){return r.json();});
   var tok=p&&p.data&&p.data.claim_token;
   if(!tok){window.__wb={state:'no-token',msg:JSON.stringify(p).slice(0,200)};return;}
   var el=document.getElementById('wbCap');
   if(!el){el=document.createElement('div');el.id='wbCap';el.style.cssText='position:fixed;left:-9999px;top:0';document.body.appendChild(el);}
   var btn=document.getElementById('wbCapBtn');
   if(!btn){btn=document.createElement('button');btn.id='wbCapBtn';btn.style.cssText='position:fixed;left:-9999px;top:0';document.body.appendChild(btn);}
   var param=null;
   S('captcha');
   window.__wbLog=[];
   await new Promise(function(res,rej){
    try{window.initAliyunCaptcha({SceneId:'1pkmy0x3',prefix:'hk1r5l',mode:'popup',
      element:'#wbCap',button:'#wbCapBtn',language:'cn',
      captchaVerifyCallback:function(q){param=q;window.__wbLog.push('callback');res();return Promise.resolve({captchaResult:true,bizResult:true});},
      getInstance:function(i){window.__wbInst=i;window.__wbLog.push('instance');},
      onError:function(e){window.__wbLog.push('onError:'+e);rej(new Error('captcha:'+e));}});
    }catch(e){window.__wbLog.push('throw:'+e);rej(e);}
    setTimeout(function(){if(!param){try{btn.click();window.__wbLog.push('clicked');}catch(e){window.__wbLog.push('click-err:'+e);}}},600);
    setTimeout(function(){if(!param){var cap=document.querySelector('[class*=captcha],[id*=captcha]');window.__wbLog.push('dom:'+(cap?cap.className+'|'+cap.id:document.body.innerHTML.slice(0,160)));rej(new Error('captcha-timeout log='+window.__wbLog.join(',')));}},35000);
   });
   S('claim');
   var c=await fetch('/api/web/points/v2/daily-claim',{method:'POST',credentials:'include',
    headers:H,
    body:JSON.stringify({claim_token:tok,captcha_param:param})}).then(function(r){return r.json();});
   var g=(c&&c.data&&c.data.granted_points)||0;
   window.__wb={state:g>0?'claimed':'claim-empty',msg:JSON.stringify(c).slice(0,200),points:g};
  }catch(e){window.__wb={state:'error',msg:String(e).slice(0,200)};}
 })();
 return 'started';
})()
"""

final class Runner: NSObject, WKNavigationDelegate {
    var web: WKWebView!
    var window: NSWindow!
    var timer: Timer?
    var deadline: Date!
    var lastState = ""
    let token: String
    init(token: String) { self.token = token }

    func emit(_ state: String, _ points: Double, _ msg: String) -> Never {
        let obj: [String: Any] = ["state": state, "points": points, "msg": msg]
        if let data = try? JSONSerialization.data(withJSONObject: obj),
           let s = String(data: data, encoding: .utf8) {
            print(s)
        }
        fflush(stdout)
        exit(state == "granted" ? 0 : 1)
    }

    func start() {
        let cfg = WKWebViewConfiguration()
        cfg.websiteDataStore = .nonPersistent()
        web = WKWebView(frame: NSRect(x: 0, y: 0, width: 390, height: 844), configuration: cfg)
        web.navigationDelegate = self
        window = NSWindow(contentRect: NSRect(x: -2000, y: 0, width: 390, height: 844),
                          styleMask: [.borderless], backing: .buffered, defer: false)
        window.contentView = web
        window.alphaValue = 0.02
        window.orderFrontRegardless()

        var props: [HTTPCookiePropertyKey: Any] = [:]
        props[.name] = "raccoon_token"
        props[.value] = token
        props[.domain] = ".xiaohuanxiong.com"
        props[.path] = "/"
        props[.expires] = Date().addingTimeInterval(3600 * 24 * 30)
        if let cookie = HTTPCookie(properties: props) {
            cfg.websiteDataStore.httpCookieStore.setCookie(cookie)
        }
        deadline = Date().addingTimeInterval(timeoutSeconds)
        timer = Timer.scheduledTimer(withTimeInterval: 1.5, repeats: true) { [weak self] _ in
            self?.tick()
        }
        guard let url = URL(string: "https://xiaohuanxiong.com/work") else {
            emit("failed", 0, "bad url"); return
        }
        var req = URLRequest(url: url)
        req.cachePolicy = .reloadIgnoringLocalCacheData
        req.timeoutInterval = 30
        web.load(req)
    }

    func tick() {
        if Date() > deadline {
            emit("failed", 0, "超时（最后状态：\(lastState)）")
        }
        web.evaluateJavaScript(
            "window.__wb ? JSON.stringify(window.__wb) : (window.__wbStarted ? window.__wbState : '')"
        ) { [weak self] result, error in
            guard let self = self else { return }
            if error != nil { return }
            let s = (result as? String) ?? ""
            if !s.isEmpty { self.lastState = s }
            guard s.hasPrefix("{"),
                  let data = s.data(using: .utf8),
                  let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
            else { return }
            let state = (obj["state"] as? String) ?? ""
            let msg = (obj["msg"] as? String) ?? ""
            let pts = (obj["points"] as? NSNumber)?.doubleValue ?? 0
            switch state {
            case "claimed": self.emit("granted", pts, msg)
            case "claim-empty", "no-token": self.emit("manual", 0, "\(state) \(msg)")
            case "error": self.emit("failed", 0, msg)
            default: break
            }
        }
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        let js = claimJS.replacingOccurrences(of: "__WB_TOKEN__", with: token)
        webView.evaluateJavaScript(js) { result, error in
            if let error = error {
                FileHandle.standardError.write("注入失败：\(error.localizedDescription)\n".data(using: .utf8)!)
            } else {
                _ = result
            }
        }
    }

    func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
        emit("failed", 0, error.localizedDescription)
    }
}

let app = NSApplication.shared
app.setActivationPolicy(.accessory)
let runner = Runner(token: token)
runner.start()
app.run()
