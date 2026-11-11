from gpiozero import MCP3008, Button
from datetime import datetime
import time, os, csv, subprocess

# ===== 設定 =====
BOOTH_ID = "A"        # 2台目のラズパイ4では "B"
THRESHOLD = 60        # この値以上になったらハイタッチ
RELEASE = 40          # この値を下回ったら、次のハイタッチを受け付ける
COOLDOWN = 0.8        # 1回検知したら、この秒数は次を数えない
LOG_DIR = "/home/pi/hightouch_logs"
SHUTDOWN_PIN = 21     # 40番ピン。ボタンを3秒長押しでシャットダウン
# ================

fsr = MCP3008(channel=0)
os.makedirs(LOG_DIR, exist_ok=True)

def read_value(n=5):
    """FSRの値を0〜100で読む(5回の平均)"""
    return sum(fsr.value for _ in range(n)) / n * 100

def write_log(now, power, count):
    """1時間ごとのファイルに1行書き足す"""
    path = os.path.join(LOG_DIR, now.strftime("hightouch_%Y-%m-%d_%H.csv"))
    is_new = not os.path.exists(path)
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if is_new:
            w.writerow(["日時", "ブース", "強さ", "通し回数"])
        w.writerow([now.strftime("%Y-%m-%d %H:%M:%S"), BOOTH_ID, power, count])
        f.flush()
        os.fsync(f.fileno())   # 電源が切れても消えないよう、すぐSDカードに書き込む

def shutdown():
    print("シャットダウンします")
    subprocess.call(["sudo", "shutdown", "-h", "now"])

button = Button(SHUTDOWN_PIN, hold_time=3)
button.when_held = shutdown

print(f"起動しました(ブース{BOOTH_ID}) しきい値: {THRESHOLD}")

touching = False
peak = 0
count = 0
last_hit = 0

while True:
    v = read_value()
    now = time.monotonic()

    # しきい値を超えた瞬間
    if not touching and v >= THRESHOLD and now - last_hit >= COOLDOWN:
        touching = True
        peak = v

    # 超えている間は一番強い値を記録し、下回ったら1回として保存
    elif touching:
        peak = max(peak, v)
        if v < RELEASE:
            touching = False
            last_hit = now
            count += 1
            power = round(peak)
            write_log(datetime.now(), power, count)
            print(f"ハイタッチ！ {count}回目 強さ: {power}")

    time.sleep(0.005)