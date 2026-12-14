# 会場へ行く前に、管理者の PowerShell で一度実行する。
# ホットスポットのアドレスを 192.168.237.1 に固定し、その 5080 番を開ける。
# 会場のネットワークが Windows の初期値 192.168.137.x でも、番号が重ならないようにするため。
# 当日、会場では実行しない。
#
#   powershell -ExecutionPolicy Bypass -File .\allow-hotspot.ps1
#
# 展示が終わったら、元のアドレスに戻して規則を消す:
#   powershell -ExecutionPolicy Bypass -File .\allow-hotspot.ps1 -Restore

param(
    [switch]$Restore
)

$ErrorActionPreference = "Stop"
$Pinned = "192.168.237.1"
$Default = "192.168.137.1"
$Rule = "HighFive hotspot 5080"
$RegPath = "HKLM:\SYSTEM\CurrentControlSet\Services\SharedAccess\Parameters"

$admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $admin) {
    Write-Error "管理者として実行してください（PowerShell を右クリック → 管理者として実行）"
}

function Set-StringValue([string]$Name, [string]$Value) {
    $exists = Get-ItemProperty -Path $RegPath -Name $Name -ErrorAction SilentlyContinue
    if ($null -eq $exists) {
        New-ItemProperty -Path $RegPath -Name $Name -PropertyType String -Value $Value | Out-Null
    } else {
        Set-ItemProperty -Path $RegPath -Name $Name -Value $Value
    }
}

function Restart-HotspotServices {
    foreach ($name in @("icssvc", "SharedAccess")) {
        if (Get-Service -Name $name -ErrorAction SilentlyContinue) {
            Stop-Service -Name $name -Force -ErrorAction SilentlyContinue
        }
    }
    Start-Sleep -Seconds 2
    foreach ($name in @("SharedAccess", "icssvc")) {
        if (Get-Service -Name $name -ErrorAction SilentlyContinue) {
            Start-Service -Name $name -ErrorAction SilentlyContinue
        }
    }
}

function Get-HotspotAddresses {
    $found = @()
    $adapters = @(Get-NetAdapter -IncludeHidden -ErrorAction SilentlyContinue | Where-Object {
        $_.InterfaceDescription -match "Wi-Fi Direct Virtual|Hosted Network|Microsoft Wi-Fi Direct"
    })
    foreach ($adapter in $adapters) {
        $ips = @(Get-NetIPAddress -InterfaceIndex $adapter.ifIndex -AddressFamily IPv4 -ErrorAction SilentlyContinue)
        foreach ($ip in $ips) {
            if (-not $ip.IPAddress -or $ip.IPAddress -like "169.254.*" -or $ip.IPAddress -eq "127.0.0.1") {
                continue
            }
            if ($found -notcontains $ip.IPAddress) {
                $found += $ip.IPAddress
            }
        }
    }
    return $found
}

function Set-HotspotFirewall([string[]]$Addresses) {
    Get-NetFirewallRule -DisplayName $Rule -ErrorAction SilentlyContinue | Remove-NetFirewallRule
    New-NetFirewallRule -DisplayName $Rule -Direction Inbound -Action Allow -Protocol TCP -LocalPort 5080 -LocalAddress ($Addresses -join ",") | Out-Null
    Write-Host "受信を許可しました: TCP 5080 → $($Addresses -join ', ')"
}

if ($Restore) {
    if (Test-Path $RegPath) {
        Set-StringValue "ScopeAddress" $Default
        Set-StringValue "ScopeAddressBackup" $Default
        Restart-HotspotServices
        Write-Host "ホットスポットのアドレスを $Default に戻しました。反映には、ホットスポットをオフにしてからオンにしてください。"
    }
    Get-NetFirewallRule -DisplayName $Rule -ErrorAction SilentlyContinue | Remove-NetFirewallRule
    Write-Host "受信規則を削除しました: $Rule"
    exit 0
}

if (-not (Test-Path $RegPath)) {
    Write-Error "モバイルホットスポットを一度オンにしてから、もう一度実行してください。"
}

$previous = [string](Get-ItemProperty -Path $RegPath -Name "ScopeAddress" -ErrorAction SilentlyContinue).ScopeAddress
$alreadyPinned = ($previous -eq $Pinned)

Set-StringValue "ScopeAddress" $Pinned
Set-StringValue "ScopeAddressBackup" $Pinned
Set-StringValue "StandaloneDhcpAddress" $Pinned
Restart-HotspotServices

Write-Host "ホットスポットのアドレスを $Pinned に書き込みました。"
Write-Host "モバイルホットスポットをオフにしてから、もう一度オンにしてください。90秒待ちます。"

$deadline = (Get-Date).AddSeconds(90)
$seen = @()
while ((Get-Date) -lt $deadline) {
    $now = @(Get-HotspotAddresses)
    if ($now.Count -gt 0) { $seen = $now }
    $pinnedNow = @($seen | Where-Object { $_ -eq $Pinned -or $_.StartsWith("192.168.237.") })
    if ($pinnedNow.Count -gt 0) { break }
    Start-Sleep -Seconds 2
}

# 固定が効いたアドレスと、Windowsが無視して初期値のままのアドレス。どちらになっても当日に規則を直さない。
$allow = @($Pinned, $Default)
foreach ($ip in $seen) {
    if ($allow -notcontains $ip) { $allow += $ip }
}
Set-HotspotFirewall $allow

$onPinned = @($seen | Where-Object { $_ -eq $Pinned -or $_.StartsWith("192.168.237.") })
$onDefault = @($seen | Where-Object { $_.StartsWith("192.168.137.") })

if ($onPinned.Count -gt 0) {
    Write-Host ""
    Write-Host "結果: 固定できました"
    Write-Host "当日のアドレス: $Pinned"
    Write-Host "会場のネットワークが 192.168.137.x でも、このホットスポットとは重なりません。"
    Write-Host "確認: http://${Pinned}:5080/health"
    exit 0
}

if ($seen.Count -eq 0) {
    Write-Host ""
    Write-Host "ホットスポットがオンのアドレスを読めませんでした。オンにしてから、もう一度実行してください。"
    exit 0
}

if ($alreadyPinned -and $onDefault.Count -gt 0) {
    Write-Host ""
    Write-Host "結果: この Windows はホットスポットのアドレスを変更できません"
    Write-Host "当日のアドレス: $Default"
    Write-Host "当日の共有元は、スマホの USB テザリングにしてください。会場の Wi-Fi や有線にはつなぎません。"
    Write-Host "確認: http://${Default}:5080/health"
    exit 0
}

Write-Host ""
Write-Host "まだ $Default のままです。PC を再起動し、ホットスポットをオンにしてから、このスクリプトをもう一度実行してください。"
Write-Host "再起動後もアドレスが $Pinned にならないときだけ、変更できない Windows です。そのときはスクリプトがそう表示します。"
exit 0
