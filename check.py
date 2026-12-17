from gpiozero import MCP3008, Button, LED
from datetime import datetime
import time, os, csv, json, uuid, subprocess, signal, sys, threading
from sender import EventSender
from venue import discover_server_url, load_networks, sound_server_url

try:
    sys.stdout.reconfigure(line_buffering=True)  # systemd のログに、その場で出す
except (AttributeError, OSError):
    pass

# ===== 設定 =====
DEVICE_ID = "glove-1"     # 2台目のラズパイ4では "glove-2"
EVENT_TYPE = "highfive"
# 送信先は venue.py が決める（会場PCのホットスポットのゲートウェイ :5080）。
# 実験で固定するときだけ、環境変数 HIGHFIVE_SERVER を置く。
THRESHOLD = 60            # この値以上になったらハイタッチ
RELEASE = 40              # この値を下回ったら、次のハイタッチを受け付ける
COOLDOWN = 0.8            # 1回検知したら、この秒数は次を数えない
HOLD_TIME = 3             # ボタンの長押し時間(秒)
LOG_DIR = "/home/tonton/misoten2027/hightouch_logs"

SHUTDOWN_PIN = 21         # 40番ピン:シャットダウンボタン
PAUSE_PIN = 20            # 38番ピン:一時停止ボタン
RED_LED_PIN = 16          # 36番ピン:停止LED(赤)
GREEN_LED_PIN = 26        # 37番ピン:稼働中LED(緑)
# ================

BOOT_ID = str(uuid.uuid4())   # 起動するたびに新しく作る
seq = 0                       # 起動後の連番(ハイタッチごとに1増やす)
paused = threading.Event()    # セットされている間は一時停止中

fsr = MCP3008(channel=0)
red = LED(RED_LED_PIN)
green = LED(GREEN_LED_PIN)
os.makedirs(LOG_DIR, exist_ok=True)
sender = EventSender(discover_server_url() or "", url_provider=discover_server_url)
sound_sender = EventSender(
    sound_server_url() or "",
    url_provider=sound_server_url,
    path="/highfive",
    label="音",
    timeout=1.5,
)


# ---------- LEDと状態 ----------
def show_state():
    """今の状態をLEDに表示する"""
    if paused.is_set():
        green.off()
        red.on()
    else:
        red.off()
        green.on()

def leds_off():
    red.off()
    green.off()

def toggle_pause():
    """一時停止ボタンを3秒長押ししたときに呼ばれる"""
    if paused.is_set():
        paused.clear()
        print("再開しました(手が離れるまで受け付けません)")
    else:
        paused.set()
        print("一時停止しました")
    show_state()


# ---------- シャットダウンと終了 ----------
def shutdown():
    print("シャットダウンします")
    leds_off()
    subprocess.call(["sudo", "shutdown", "-h", "now"])

def on_exit(signum, frame):
    """プログラムが止められたときに、LEDを消して終わる"""
    print("プログラムを終了します")
    leds_off()
    sys.exit(0)

signal.signal(signal.SIGTERM, on_exit)   # systemctl stop やシャットダウン時
signal.signal(signal.SIGINT, on_exit)    # Ctrl+C や Thonny の停止ボタン


# ---------- ボタン ----------
shutdown_button = Button(SHUTDOWN_PIN, hold_time=HOLD_TIME)
shutdown_button.when_held = shutdown

pause_button = Button(PAUSE_PIN, hold_time=HOLD_TIME)
pause_button.when_held = toggle_pause


# ---------- センサーと記録 ----------
def read_value(n=5):
    """FSRの値を0〜100で読む(5回の平均)"""
    return sum(fsr.value for _ in range(n)) / n * 100

def make_event(seq):
    """サーバーに送る予定のデータ"""
    return {
        "deviceId": DEVICE_ID,
        "bootId": BOOT_ID,
        "seq": seq,
        "type": EVENT_TYPE,
    }

def write_log(now, event, power):
    """1時間ごとのファイルに1行書き足す"""
    path = os.path.join(LOG_DIR, now.strftime("hightouch_%Y-%m-%d_%H.csv"))
    is_new = not os.path.exists(path)
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if is_new:
            w.writerow(["recordedAt", "deviceId", "bootId", "seq", "type", "power"])
        w.writerow([
            now.strftime("%Y-%m-%d %H:%M:%S"),
            event["deviceId"],
            event["bootId"],
            event["seq"],
            event["type"],
            power,
        ])
        f.flush()
        os.fsync(f.fileno())   # 電源が切れても消えないよう、すぐSDカードに書き込む

def on_highfive(event):
    """ハイタッチを数えたときに呼ばれる。手袋の光や音の処理は後からここに書く"""
    pass


# ---------- メインの処理 ----------
print(f"起動しました deviceId: {DEVICE_ID}  bootId: {BOOT_ID}  しきい値: {THRESHOLD}")
_names = [item["SSID"] for item in load_networks() if item.get("SSID")]
if _names:
    print("会場ホットスポット: " + "、".join(_names))
if os.environ.get("HIGHFIVE_SERVER", "").strip():
    print("送信先は環境変数 HIGHFIVE_SERVER で固定しています")
_url = sender.server_url or "未定（ホットスポット接続後に自動で決まります）"
_reached = sender.check_server()
_url = sender.server_url or _url
print(f"送信先: {_url}  ->  {'つながりました' if _reached else 'つながりません（あとで自動で送り直します）'}")
_sound = sound_sender.server_url or "未定（ホットスポット接続後に自動で決まります）"
_sound_ok = sound_sender.check_server()
_sound = sound_sender.server_url or _sound
print(f"音: {_sound}  ->  {'つながりました' if _sound_ok else 'つながりません（あとで自動で送り直します）'}")
show_state()

touching = False     # しきい値を超えている途中か
peak = 0
last_hit = 0
armed = False        # 受け付けてよい状態か(起動直後と再開直後は、値が下がるまで待つ)
was_paused = False

while True:
    # 一時停止中は、センサーを読まずに待つ
    if paused.is_set():
        if not was_paused:
            touching = False     # 押している途中のハイタッチは捨てる
            was_paused = True
        time.sleep(0.05)
        continue

    # 再開した直後は、手が離れるまで受け付けない
    if was_paused:
        was_paused = False
        armed = False

    v = read_value()
    now = time.monotonic()

    if not armed:
        if v < RELEASE:
            armed = True
        time.sleep(0.005)
        continue

    # しきい値を超えた瞬間
    if not touching and v >= THRESHOLD and now - last_hit >= COOLDOWN:
        touching = True
        peak = v

    # 超えている間は一番強い値を記録し、下回ったら1回として保存
    elif touching:
        peak = max(peak, v)
        if v < RELEASE:
            touching = False
            if paused.is_set():   # 判定中に一時停止された場合は数えない
                continue
            last_hit = now
            seq += 1
            event = make_event(seq)
            write_log(datetime.now(), event, round(peak))
            sender.send(event)
            sound_sender.send(event)
            print("ハイタッチ！ 送信:", json.dumps(event, ensure_ascii=False))
            threading.Thread(target=on_highfive, args=(event,), daemon=True).start()

    time.sleep(0.005)