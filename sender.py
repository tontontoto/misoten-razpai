"""ハイタッチの通知を、会場PCのバックエンド（POST /events）へ送る。

決まり（miso-ten の docs/05-interfaces.md・UC-01）:
- 送るのは最新の1件だけ。送れない間に次のハイタッチが来たら、古いものは捨てる
- 送り直すときは、同じ番号（seq）のまま送る（サーバーが二重に数えない）
- 200 が返ったら成功（accepted:false は「前に送ったものが届いていた」という意味で、これも成功）
- 400 / 413 / 415 は、送り直しても直らないので捨てる
- 5xx や通信できないときは、同じ1件を送り直す
センサーの読み取りを止めないよう、送信は別のスレッドで行う。標準ライブラリだけで動く。
"""
import json
import threading
import time
import urllib.error
import urllib.request

DROP_STATUS = (400, 413, 415)   # 送り直しても直らない応答


class EventSender:
    def __init__(self, server_url, timeout=3.0, retry_interval=1.0, url_provider=None, path="/events", label="送信"):
        self.server_url = (server_url or "").rstrip("/")
        self.timeout = timeout                  # 1回の送信を待つ秒数
        self.retry_interval = retry_interval    # 失敗したとき、次に送り直すまでの秒数
        self.url_provider = url_provider        # 呼ぶと今の送信先を返す。未接続なら None
        self.path = path if path.startswith("/") else "/" + path
        self.label = label
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._pending = None                    # まだ送れていない通知（最新の1件だけ）
        threading.Thread(target=self._run, daemon=True).start()

    def _refresh_url(self):
        """会場PCのアドレスが後から分かったとき、次の送信からそこへ送る"""
        if self.url_provider is None:
            return
        try:
            url = self.url_provider()
        except Exception as e:
            print(f"[{self.label}] 送信先を調べられませんでした: {e}")
            return
        if not url:
            return
        url = url.rstrip("/")
        if url == self.server_url:
            return
        if self.server_url:
            print(f"[{self.label}] 送信先を {self.server_url} から {url} に変更しました")
        else:
            print(f"[{self.label}] 送信先が決まりました: {url}")
        self.server_url = url

    def check_server(self):
        """起動時の確認用。サーバーにつながれば True"""
        self._refresh_url()
        if not self.server_url:
            return False
        try:
            with urllib.request.urlopen(self.server_url + "/health", timeout=self.timeout) as res:
                return res.status == 200
        except (urllib.error.URLError, OSError):
            return False

    def send(self, event):
        """通知を送る列に入れる（すぐ戻る）。未送信の古い通知があれば、捨てて入れ替える"""
        with self._lock:
            if self._pending is not None:
                print(f"[{self.label}] 未送信の seq={self._pending['seq']} を捨てて、最新の seq={event['seq']} を送ります")
            self._pending = event
        self._wake.set()

    def _post(self, event):
        """1件送って (HTTPステータス, 応答) を返す。通信できなければ (None, エラー内容)"""
        self._refresh_url()
        if not self.server_url:
            return None, "会場PCがまだ見つかりません"
        req = urllib.request.Request(
            self.server_url + self.path,
            data=json.dumps(event).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as res:
                return res.status, res.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8", "replace")
        except (urllib.error.URLError, OSError) as e:
            return None, str(e)

    def _run(self):
        while True:
            self._wake.wait()
            with self._lock:
                self._wake.clear()
                event = self._pending
            if event is None:
                continue

            status, body = self._post(event)
            if status == 200 or status in DROP_STATUS:
                if status == 200:
                    print(f"[{self.label}] OK seq={event['seq']} {body}")
                else:
                    print(f"[{self.label}] 不正な通知なので捨てました seq={event['seq']} {status} {body}")
                with self._lock:
                    if self._pending is event:   # 送っている間に次のハイタッチが来ていなければ空にする
                        self._pending = None
            else:
                print(f"[{self.label}] 失敗。{self.retry_interval}秒後に送り直します seq={event['seq']} {status} {body}")
                time.sleep(self.retry_interval)

            with self._lock:
                if self._pending is not None:     # 残っていれば（最新の1件を）送る
                    self._wake.set()
