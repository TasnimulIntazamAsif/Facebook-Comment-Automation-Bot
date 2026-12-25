$adb = "C:\github Asi\Facebook-Comment-Automation-Bot\Socket\android-sdk-platform-tools-adb-37-0-4\platform-tools\adb.exe"
$apk = "C:\github Asi\Facebook-Comment-Automation-Bot\Socket\socksdroid-1.0.4.apk"
$ips = @("192.168.2.76","192.168.2.77","192.168.2.78","192.168.2.80","192.168.2.81","192.168.2.82","192.168.2.84","192.168.2.85","192.168.2.87","192.168.2.88","192.168.2.89","192.168.2.90","192.168.2.91","192.168.2.92","192.168.2.93","192.168.2.94")

function Get-TapPoint([string]$xml, [string]$btn) {
    $pat = 'text="' + $btn + '"[^>]*bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"'
    $m = [regex]::Match($xml, $pat)
    if ($m.Success) {
        $x = [int](([int]$m.Groups[1].Value + [int]$m.Groups[3].Value) / 2)
        $y = [int](([int]$m.Groups[2].Value + [int]$m.Groups[4].Value) / 2)
        return @($x, $y)
    }
    return $null
}

foreach ($ip in $ips) {
    $d = "$ip`:5555"
    & $adb -s $d shell settings put global verifier_verify_adb_installs 0 | Out-Null
    & $adb -s $d shell settings put global package_verifier_enable 0 | Out-Null
    & $adb -s $d shell settings put secure install_non_market_apps 1 | Out-Null

    $job = Start-Job -ArgumentList $adb, $apk, $d -ScriptBlock {
        param($a, $p, $dev)
        & $a -s $dev install -r $p 2>&1 | Out-String
    }

    # Watch for Play Protect dialogs and dismiss them while install runs
    for ($i = 0; $i -lt 10; $i++) {
        Start-Sleep -Seconds 6
        if ($job.State -ne "Running") { break }
        $focus = (& $adb -s $d shell dumpsys window 2>$null | Select-String "mCurrentFocus" | ForEach-Object { $_.Line })
        if ($focus -match "protect|verifier|PlayProtect") {
            & $adb -s $d shell uiautomator dump /data/local/tmp/pp.xml | Out-Null
            $xml = & $adb -s $d shell cat /data/local/tmp/pp.xml
            $tapped = $false
            foreach ($btn in @("Install anyway", "Don't send", "Got it", "Allow", "OK")) {
                $pt = Get-TapPoint $xml $btn
                if ($pt) {
                    & $adb -s $d shell input tap $pt[0] $pt[1] | Out-Null
                    $tapped = $true
                    break
                }
            }
            if (-not $tapped) {
                $md = Get-TapPoint $xml "More details"
                if ($md) {
                    & $adb -s $d shell input tap $md[0] $md[1] | Out-Null
                    Start-Sleep -Seconds 4
                    & $adb -s $d shell uiautomator dump /data/local/tmp/pp2.xml | Out-Null
                    $xml2 = & $adb -s $d shell cat /data/local/tmp/pp2.xml
                    $ia = Get-TapPoint $xml2 "Install anyway"
                    if ($ia) { & $adb -s $d shell input tap $ia[0] $ia[1] | Out-Null }
                }
            }
        }
    }

    $r = $job | Wait-Job -Timeout 40 | Receive-Job
    if ($job.State -eq "Running") {
        Stop-Job $job
        "$d => HUNG/TIMEOUT"
    } else {
        $line = ($r -join " ").Trim()
        "$d => $line"
    }
    $job | Remove-Job -Force
}
