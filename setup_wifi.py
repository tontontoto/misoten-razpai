#!/usr/bin/env python3
"""会場PCのモバイルホットスポットを覚え、起動のたびに接続する。

venue.conf のネットワーク名とパスワードを、ラズパイのWi-Fi設定へ登録する。
組は何件でも書け、起動時は電波が出ているほうへ自動でつながる。つながったあと、
会場PCのアドレス（ゲートウェイ）を表示する。

使い方（ラズパイで）:
    sudo python3 setup_wifi.py --install

--install は、起動時にこのスクリプトと check.py が動くよう登録する。
ホットスポットがその場でOFFでも、名前とパスワードの登録は残る。
"""
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request

from venue import CONF_PATH, discover_server_url, gateway_ip, load_conf, load_networks

CONN = "venue-pc"
BEGIN = "# venue-pc begin"
END = "# venue-pc end"


def nmcli(*args):
    result = subprocess.run(["nmcli", *args], capture_output=True, text=True)
    if result.returncode == 0:
        message = result.stdout.strip()
    else:
        message = (result.stderr or result.stdout).strip()
    return result.returncode, message


def service_active(name):
    if not shutil.which("systemctl"):
        return False
    result = subprocess.run(["systemctl", "is-active", "--quiet", name])
    return result.returncode == 0


def backend():
    """今動いているWi-Fiの仕組み。Raspberry Pi OS の新しい方は NetworkManager"""
    if shutil.which("nmcli") and service_active("NetworkManager"):
        return "nm"
    if shutil.which("wpa_cli") or os.path.exists("/etc/wpa_supplicant/wpa_supplicant.conf"):
        return "wpa"
    if shutil.which("nmcli"):
        return "nm-stopped"
    return None


def connection_names():
    code, message = nmcli("-t", "-f", "NAME", "connection", "show")
    if code != 0:
        return []
    return [line.strip() for line in message.splitlines() if line.strip()]


def venue_connection_name(index):
    return f"venue-{index}"


def our_connection(name):
    """このスクリプトが登録した接続。昔の1件だけの名前 venue-pc も含む"""
    if name == CONN:
        return True
    number = name[6:] if name.startswith("venue-") else ""
    return number.isdigit() and number != "0"


def save_nm(conf, networks):
    """NetworkManager にホットスポットを全部登録する。電波があるほうへ自動でつながる"""
    iface = conf.get("IFACE") or "wlan0"
    keep = []
    for index, net in enumerate(networks, start=1):
        name = venue_connection_name(index)
        keep.append(name)
        code, message = save_one_nm(name, net["SSID"], net["PASSWORD"], iface, 300 - index)
        if code != 0:
            return code, message
        silence_duplicate_profiles(net["SSID"], keep)
    remove_stale_profiles(keep)
    return 0, ""


def save_one_nm(name, ssid, password, iface, priority):
    if name not in connection_names():
        code, message = nmcli(
            "connection", "add", "type", "wifi",
            "ifname", iface,
            "con-name", name,
            "ssid", ssid,
            "wifi-sec.key-mgmt", "wpa-psk",
            "wifi-sec.psk", password,
        )
        if code != 0:
            return code, message or "接続の登録に失敗しました"
    code, message = nmcli(
        "connection", "modify", name,
        "connection.interface-name", iface,
        "connection.autoconnect", "yes",
        "connection.autoconnect-priority", str(priority),
        "connection.autoconnect-retries", "0",
        "802-11-wireless.ssid", ssid,
        "802-11-wireless.mode", "infrastructure",
        "802-11-wireless.powersave", "2",
        "wifi-sec.key-mgmt", "wpa-psk",
        "wifi-sec.psk", password,
        "ipv4.method", "auto",
        "ipv4.route-metric", "50",
    )
    if code != 0:
        return code, message or "接続の更新に失敗しました"
    return 0, ""


def silence_duplicate_profiles(ssid, keep):
    """同じネットワーク名の古い登録が先につながると、パスワード更新が効かない"""
    code, message = nmcli("-t", "-f", "NAME,TYPE", "connection", "show")
    if code != 0:
        return
    for line in message.splitlines():
        name, sep, kind = line.partition(":")
        if not sep or kind != "802-11-wireless" or name in keep:
            continue
        code, current = nmcli("-g", "802-11-wireless.ssid", "connection", "show", name)
        if code == 0 and current.strip() == ssid:
            nmcli("connection", "modify", name, "connection.autoconnect", "no")
            print(f"同じ名前の古い接続「{name}」の自動接続を止めました")


def remove_stale_profiles(keep):
    for name in connection_names():
        if our_connection(name) and name not in keep:
            nmcli("connection", "delete", name)
            print(f"一覧から外した接続「{name}」を消しました")


def visible_ssids():
    """今見えているネットワーク名。一覧を取れないときは None"""
    nmcli("device", "wifi", "rescan")
    code, message = nmcli("-t", "-f", "SSID", "device", "wifi", "list")
    if code != 0:
        return None
    return {line.strip() for line in message.splitlines() if line.strip()}


def bring_up_nm(networks):
    """見えているホットスポットへ今すぐ接続する。全部OFFでも、登録自体は残っている"""
    visible = visible_ssids()
    candidates = []
    for index, net in enumerate(networks, start=1):
        if visible is not None and net["SSID"] not in visible:
            continue
        candidates.append((venue_connection_name(index), net["SSID"]))
    if not candidates:
        print("今は覚えたホットスポットの電波がありません")
        print("名前とパスワードは覚えました。どれかをONにしてラズパイを起動すれば、自動でつながります")
        return False
    for name, ssid in candidates:
        try:
            result = subprocess.run(
                ["nmcli", "connection", "up", name],
                capture_output=True, text=True, timeout=25,
            )
        except subprocess.TimeoutExpired:
            print(f"「{ssid}」への接続に時間がかかっています。起動後も自動で再試行します")
            return False
        if result.returncode == 0:
            print(f"「{ssid}」につながりました")
            return True
        message = (result.stderr or result.stdout).strip()
        print(f"「{ssid}」には今はつながりませんでした:", message)
    print("名前とパスワードは覚えました。どれかをONにしてラズパイを起動すれば、自動でつながります")
    return False


def replace_marked_block(text, block):
    """設定ファイルの中の、このスクリプトが書いた区間だけを差し替える"""
    section = f"{BEGIN}\n{block.rstrip()}\n{END}\n"
    if BEGIN in text and END in text:
        pre, rest = text.split(BEGIN, 1)
        _, post = rest.split(END, 1)
        if post.startswith("\n"):
            post = post[1:]
        return pre.rstrip() + "\n\n" + section
    base = text.rstrip()
    if base:
        base += "\n\n"
    return base + section


def network_block(ssid, password, priority=100):
    """wpa_supplicant 用の1件。パスワードはハッシュにして、平文の行は残さない"""
    if shutil.which("wpa_passphrase"):
        out = subprocess.check_output(["wpa_passphrase", ssid, password], text=True)
        lines = [line for line in out.splitlines() if not line.strip().startswith("#psk=")]
        body = "\n".join(lines).strip()
        return body.replace("\n}", f"\n\tpriority={priority}\n}}")
    escaped_ssid = ssid.replace("\\", "\\\\").replace('"', '\\"')
    escaped_psk = password.replace("\\", "\\\\").replace('"', '\\"')
    return (
        "network={\n"
        f'\tssid="{escaped_ssid}"\n'
        f'\tpsk="{escaped_psk}"\n'
        "\tkey_mgmt=WPA-PSK\n"
        f"\tpriority={priority}\n"
        "}"
    )


def wpa_conf_path(iface):
    specific = f"/etc/wpa_supplicant/wpa_supplicant-{iface}.conf"
    generic = "/etc/wpa_supplicant/wpa_supplicant.conf"
    if os.path.exists(specific):
        return specific
    return generic


def save_wpa(conf, networks):
    iface = conf.get("IFACE") or "wlan0"
    path = wpa_conf_path(iface)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            current = f.read()
    else:
        current = (
            "ctrl_interface=DIR=/var/run/wpa_supplicant GROUP=netdev\n"
            "update_config=1\n"
            "country=JP\n"
        )
    blocks = [
        network_block(net["SSID"], net["PASSWORD"], priority=100 - index)
        for index, net in enumerate(networks)
    ]
    updated = replace_marked_block(current, "\n\n".join(blocks))
    with open(path, "w", encoding="utf-8") as f:
        f.write(updated)
    os.chmod(path, 0o600)
    print(f"Wi-Fi設定を書きました: {path}")
    if shutil.which("wpa_cli"):
        result = subprocess.run(
            ["wpa_cli", "-i", iface, "reconfigure"],
            capture_output=True, text=True,
        )
        if result.returncode != 0:
            message = (result.stderr or result.stdout).strip()
            print("設定は保存しました。反映は次の起動時です:", message)
            return False
    return True


def disable_power_save(iface):
    """省電力で電波が切れると、ハイタッチの送信が遅れる"""
    if not shutil.which("iw"):
        return
    subprocess.run(["iw", "dev", iface, "set", "power_save", "off"], capture_output=True)


def wait_gateway(iface, seconds):
    for _ in range(seconds):
        ip = gateway_ip(iface)
        if ip:
            return ip
        time.sleep(1)
    return None


def report(conf, connected):
    iface = conf.get("IFACE") or "wlan0"
    port = conf.get("PORT") or "5080"
    disable_power_save(iface)
    ip = wait_gateway(iface, 15 if connected else 3)
    if not ip:
        print("会場PCのアドレスは、ホットスポットにつながったあとに決まります")
        return
    url = f"http://{ip}:{port}/health"
    print(f"会場PC: http://{ip}:{port}")
    try:
        with urllib.request.urlopen(url, timeout=3) as res:
            body = res.read().decode("utf-8", "replace").strip()
        print(f"バックエンドに届きました: {body}")
    except (urllib.error.URLError, OSError) as e:
        print(f"Wi-Fiはつながりました。バックエンドにはまだ届きません: {e}")
        print("会場PCでサーバーを起動し、allow-hotspot.ps1 を管理者として実行してください")


def quote_systemd(path):
    if any(ch in path for ch in " \t"):
        return '"' + path.replace('"', '\\"') + '"'
    return path


def other_check_services():
    folders = (
        "/etc/systemd/system",
        "/lib/systemd/system",
        "/usr/lib/systemd/system",
    )
    found = []
    seen = set()
    for folder in folders:
        if not os.path.isdir(folder):
            continue
        for name in os.listdir(folder):
            if not name.endswith(".service") or name in seen or name == "misoten-hightouch.service":
                continue
            path = os.path.join(folder, name)
            try:
                with open(path, encoding="utf-8", errors="replace") as f:
                    body = f.read()
            except OSError:
                continue
            if "check.py" in body:
                found.append(name)
                seen.add(name)
    return found


def write_unit(path, body):
    with open(path, "w", encoding="utf-8") as f:
        f.write(body)
    print(f"登録しました: {path}")


def install_services():
    """起動時に、先にホットスポットへ接続し、そのあと check.py を動かす"""
    script = os.path.abspath(__file__)
    base = os.path.dirname(script)
    python = sys.executable
    check = os.path.join(base, "check.py")
    wifi_unit = f"""[Unit]
Description=会場PCのモバイルホットスポットへ接続
After=NetworkManager.service
Wants=NetworkManager.service

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart={quote_systemd(python)} {quote_systemd(script)} --boot
TimeoutStartSec=40

[Install]
WantedBy=multi-user.target
"""
    write_unit("/etc/systemd/system/venue-wifi.service", wifi_unit)
    existing = other_check_services()
    if existing:
        print("check.py は既に次のサービスで起動しています:", ", ".join(existing))
        print("センサー用のサービスは新しく作りません（二重起動を避けるため）")
        print("そのサービスに After=venue-wifi.service を足すと、ホットスポット接続のあとで起動します")
    else:
        app_unit = f"""[Unit]
Description=ハイタッチ検知と会場PCへの送信
After=venue-wifi.service
Wants=venue-wifi.service

[Service]
User=tonton
WorkingDirectory={base}
ExecStart={quote_systemd(python)} {quote_systemd(check)}
Restart=always
RestartSec=3
Environment=PYTHONUNBUFFERED=1

[Install]
WantedBy=multi-user.target
"""
        write_unit("/etc/systemd/system/misoten-hightouch.service", app_unit)
        subprocess.run(["systemctl", "enable", "misoten-hightouch.service"], check=False)
    subprocess.run(["systemctl", "daemon-reload"], check=False)
    subprocess.run(["systemctl", "enable", "venue-wifi.service"], check=False)
    print("次回の起動から、会場PCのホットスポットへ自動で接続します")


def validate(networks):
    if not networks or any(not net.get("SSID") or not net.get("PASSWORD") for net in networks):
        sys.exit(f"{CONF_PATH} に SSID と PASSWORD を書いてください（見本は venue.conf.example）")
    for net in networks:
        if len(net["PASSWORD"]) < 8:
            sys.exit(f"「{net['SSID']}」の PASSWORD は8文字以上にしてください")


def _self_test():
    text = "country=JP\n\n# venue-pc begin\nold\n# venue-pc end\n"
    updated = replace_marked_block(text, "network={\n\tssid=\"new\"\n}")
    assert "old" not in updated
    assert 'ssid="new"' in updated
    assert updated.count(BEGIN) == 1
    again = replace_marked_block(updated, "network={\n\tssid=\"newer\"\n}")
    assert 'ssid="newer"' in again
    assert 'ssid="new"' not in again.replace('ssid="newer"', "")
    appended = replace_marked_block("country=JP\n", "network={}")
    assert appended.startswith("country=JP\n")
    assert BEGIN in appended
    assert our_connection("venue-pc")
    assert our_connection("venue-1")
    assert our_connection("venue-2")
    assert not our_connection("venue-home")
    assert venue_connection_name(1) == "venue-1"


def main(argv):
    if "--self-test" in argv:
        _self_test()
        print("ok")
        return 0
    if os.geteuid() != 0:
        os.execvp("sudo", ["sudo", "-E", sys.executable, *argv])

    conf = load_conf()
    networks = load_networks()
    validate(networks)
    try:
        os.chmod(CONF_PATH, 0o600)
    except OSError:
        pass

    if "--install" in argv:
        install_services()

    if shutil.which("rfkill"):
        subprocess.run(["rfkill", "unblock", "wifi"], capture_output=True)

    kind = backend()
    connected = False
    if kind == "nm":
        code, message = save_nm(conf, networks)
        if code != 0:
            print(message)
            return 1
        for net in networks:
            print(f"ホットスポット「{net['SSID']}」を覚えました")
        connected = bring_up_nm(networks)
    elif kind == "wpa":
        connected = save_wpa(conf, networks)
        for net in networks:
            print(f"ホットスポット「{net['SSID']}」を覚えました")
    elif kind == "nm-stopped":
        print("NetworkManager が止まっています。Raspberry Pi OS の Wi-Fi が有効か確認してください")
        return 1
    else:
        print("NetworkManager も wpa_supplicant も見つかりません")
        return 1

    report(conf, connected)
    # 実験用の固定URLが残っていると、ゲートウェイを使わない
    if os.environ.get("HIGHFIVE_SERVER", "").strip():
        print("環境変数 HIGHFIVE_SERVER が設定されています。本番では外すと、会場PCを自動で探します")
        print("固定中の送信先:", discover_server_url())
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
