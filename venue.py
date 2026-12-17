"""会場PCのアドレスを、起動のたびに探す。

会場が変わると、PCのIPは事前に分からない。ラズパイは会場PCの
モバイルホットスポットへ接続し、そのゲートウェイ（PC自身）の
5080番へ送る。ゲートウェイは接続時にDHCPが教えるので、IPは書き込まない。
PC側は allow-hotspot.ps1 が、会場の 192.168.137.x と重ならないよう
ホットスポットを 192.168.237.1 に固定する。固定できない Windows では
初期値 192.168.137.1 のままなので、どちらもここはゲートウェイを読む。

環境変数 HIGHFIVE_SERVER があるときだけ、そのURLを使う（実験用）。
"""
import os
import subprocess
import sys
from urllib.parse import urlparse

DIR = os.path.dirname(os.path.abspath(__file__))
CONF_PATH = os.path.join(DIR, "venue.conf")


def read_text(path):
    """UTF-8（BOM付き）と、メモ帳の UTF-16 を読む"""
    with open(path, "rb") as f:
        data = f.read()
    if data.startswith(b"\xff\xfe") or data.startswith(b"\xfe\xff"):
        return data.decode("utf-16")
    return data.decode("utf-8-sig")


def _parse_conf(text):
    """共通項目と、SSID/PASSWORD の組を順に取り出す。組は何件でも書ける"""
    conf = {"PORT": "5080", "IFACE": "wlan0", "SSID": "", "PASSWORD": ""}
    networks = []
    current = {}
    for line in text.splitlines():
        raw = line.strip()
        if not raw or raw.startswith("#") or "=" not in raw:
            continue
        key, value = raw.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if key == "SSID":
            if current:
                networks.append(current)
                current = {}
            current["SSID"] = value
        elif key == "PASSWORD":
            current["PASSWORD"] = value
        else:
            conf[key] = value
    if current:
        networks.append(current)
    if networks:
        conf["SSID"] = networks[0].get("SSID", "")
        conf["PASSWORD"] = networks[0].get("PASSWORD", "")
    if not conf.get("PORT"):
        conf["PORT"] = "5080"
    if not conf.get("IFACE"):
        conf["IFACE"] = "wlan0"
    return conf, networks


def load_conf(path=CONF_PATH):
    """venue.conf を読む。ファイルが無くても、ポートと無線の名前は既定値を返す"""
    if not os.path.exists(path):
        conf, _networks = _parse_conf("")
        return conf
    return _parse_conf(read_text(path))[0]


def load_networks(path=CONF_PATH):
    """覚えさせるホットスポットの一覧。SSID と PASSWORD の組を、書いた順で返す"""
    if not os.path.exists(path):
        return []
    return _parse_conf(read_text(path))[1]


def is_ipv4(value):
    parts = value.split(".")
    if len(parts) != 4:
        return False
    try:
        return all(0 <= int(part) <= 255 and str(int(part)) == part for part in parts)
    except ValueError:
        return False


def first_via(text):
    """`ip route` の1件からゲートウェイを取る。dev で絞った出力には dev が無いことがある"""
    for line in text.splitlines():
        parts = line.split()
        if not parts or parts[0] != "default" or "via" not in parts:
            continue
        ip = parts[parts.index("via") + 1]
        if is_ipv4(ip):
            return ip
    return None


def gateway_from_route_text(text, iface):
    """経路一覧から、指定した無線のデフォルトゲートウェイだけを取り出す"""
    for line in text.splitlines():
        parts = line.split()
        if "via" not in parts or "dev" not in parts:
            continue
        ip = parts[parts.index("via") + 1]
        dev = parts[parts.index("dev") + 1]
        if dev == iface and is_ipv4(ip):
            return ip
    return None


def ipv4_from_route_hex(hex_gw):
    """/proc/net/route のゲートウェイ（リトルエンディアンの16進）を IPv4 にする"""
    try:
        raw = bytes.fromhex(hex_gw)
    except ValueError:
        return None
    if len(raw) != 4:
        return None
    ip = ".".join(str(b) for b in reversed(raw))
    if not is_ipv4(ip) or ip == "0.0.0.0":
        return None
    return ip


def gateway_from_proc(iface):
    """/proc/net/route からゲートウェイを読む。`ip` コマンドが無いときの予備"""
    try:
        with open("/proc/net/route", encoding="ascii") as f:
            next(f, None)
            for line in f:
                parts = line.split()
                if len(parts) < 3 or parts[0] != iface or parts[1] != "00000000":
                    continue
                ip = ipv4_from_route_hex(parts[2])
                if ip:
                    return ip
    except OSError:
        return None
    return None


def gateway_ip(iface="wlan0"):
    """無線のデフォルトゲートウェイ（会場PC）を返す。未接続なら None。

    有線側のゲートウェイは会場PCではないので、使わない。
    """
    try:
        out = subprocess.check_output(
            ["ip", "-4", "route", "show", "default", "dev", iface],
            text=True,
            stderr=subprocess.DEVNULL,
        )
    except (subprocess.CalledProcessError, FileNotFoundError, OSError):
        out = ""
    found = first_via(out)
    if found:
        return found
    return gateway_from_proc(iface)


def discover_server_url(conf=None):
    """送る先の URL。未接続で、環境変数も無ければ None"""
    forced = os.environ.get("HIGHFIVE_SERVER", "").strip()
    if forced:
        return forced.rstrip("/")
    conf = conf or load_conf()
    ip = gateway_ip(conf.get("IFACE") or "wlan0")
    if not ip:
        return None
    return f"http://{ip}:{conf.get('PORT') or '5080'}"


def with_port(url, port):
    """http://ホスト:5080 を、同じホストの別ポートにする"""
    parts = urlparse(url if "://" in url else "http://" + url)
    host = parts.hostname
    if not host:
        return None
    netloc = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
    return f"{parts.scheme or 'http'}://{netloc}"


def sound_server_url(conf=None):
    """音サーバーのURL。ホストは町のサーバーと同じで、ポートは5090"""
    forced = os.environ.get("HIGHFIVE_SOUND_SERVER", "").strip()
    if forced:
        return forced.rstrip("/")
    main = discover_server_url(conf)
    if not main:
        return None
    return with_port(main, "5090")


def _self_test():
    import tempfile
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "venue.conf")
        with open(path, "w", encoding="utf-8") as f:
            f.write('\ufeff# comment\nSSID="Hall PC"\nPASSWORD="pa ss"\nPORT=\n')
        conf = load_conf(path)
        assert conf["SSID"] == "Hall PC"
        assert conf["PASSWORD"] == "pa ss"
        assert conf["PORT"] == "5080"
        assert conf["IFACE"] == "wlan0"
        assert load_networks(path) == [{"SSID": "Hall PC", "PASSWORD": "pa ss"}]
        with open(path, "w", encoding="utf-8") as f:
            f.write("PORT=5080\nSSID=mac\nPASSWORD=mac-pass\nSSID=windows\nPASSWORD=win-pass\n")
        conf = load_conf(path)
        assert conf["SSID"] == "mac"
        assert conf["PASSWORD"] == "mac-pass"
        assert load_networks(path) == [
            {"SSID": "mac", "PASSWORD": "mac-pass"},
            {"SSID": "windows", "PASSWORD": "win-pass"},
        ]

    filtered = "default via 192.168.137.1 proto dhcp src 192.168.137.42 metric 600\n"
    assert first_via(filtered) == "192.168.137.1"
    assert first_via("192.168.137.0/24 proto kernel scope link src 192.168.137.42\n") is None

    sample = "default via 192.168.137.1 dev wlan0 proto dhcp src 192.168.137.42 metric 600\n"
    assert gateway_from_route_text(sample, "wlan0") == "192.168.137.1"
    assert gateway_from_route_text(sample, "eth0") is None
    both = "default via 10.0.0.1 dev eth0 metric 100\ndefault via 192.168.137.1 dev wlan0 metric 50\n"
    assert gateway_from_route_text(both, "wlan0") == "192.168.137.1"
    assert gateway_from_route_text("default via not-an-ip dev wlan0\n", "wlan0") is None

    # 192.168.137.1 は /proc/net/route ではリトルエンディアンの 0189A8C0
    assert ipv4_from_route_hex("0189A8C0") == "192.168.137.1"
    assert ipv4_from_route_hex("00000000") is None
    assert is_ipv4("192.168.137.1")
    assert not is_ipv4("192.168.137")
    assert not is_ipv4("192.168.137.01")
    assert with_port("http://10.192.95.12:5080", "5090") == "http://10.192.95.12:5090"
    assert with_port("http://192.168.137.1:5080/", "5090") == "http://192.168.137.1:5090"


if __name__ == "__main__":
    if "--self-test" in sys.argv:
        _self_test()
        print("ok")
    else:
        url = discover_server_url()
        if url:
            print(url)
        else:
            print("ゲートウェイが見つかりません（Wi-Fi未接続）")
            sys.exit(1)
