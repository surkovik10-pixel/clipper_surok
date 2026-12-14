param([switch]$Worker, [string]$Log)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
Add-Type -AssemblyName System.IO.Compression.FileSystem
$src = Split-Path -Parent $PSCommandPath
$dst = Join-Path $env:LOCALAPPDATA 'clipper_surok'
$rt = Join-Path $dst 'runtime'
$py = Join-Path $rt 'python.exe'
$ps = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
function New-Proc($exe, $argline, $redirect) {  # запуск без окна консоли (работает и в Windows Terminal)
  $i = New-Object Diagnostics.ProcessStartInfo $exe, $argline
  $i.UseShellExecute = $false; $i.CreateNoWindow = $true
  if ($redirect) { $i.RedirectStandardOutput = $true; $i.RedirectStandardError = $true }
  [Diagnostics.Process]::Start($i)
}

if ($Worker) {
  # ---------- рабочий процесс: делает установку и пишет прогресс в лог ----------
  function P($pct, $msg) { [IO.File]::AppendAllText($Log, "$pct|$msg`n") }
  function Get-File($url, $out, $from, $to, $msg) {
    $req = [Net.WebRequest]::Create($url); $req.UserAgent = 'Mozilla/5.0'
    $res = $req.GetResponse(); $len = $res.ContentLength
    $in = $res.GetResponseStream(); $fs = [IO.File]::Create($out)
    $buf = New-Object byte[] 65536; $got = 0; $last = -1
    while (($n = $in.Read($buf, 0, $buf.Length)) -gt 0) {
      $fs.Write($buf, 0, $n); $got += $n
      if ($len -gt 0) {
        $p = [int]($from + ($to - $from) * $got / $len)
        if ($p -ne $last) { P $p ("$msg ({0} из {1} МБ)" -f [int]($got / 1MB), [int]($len / 1MB)); $last = $p }
      }
    }
    $fs.Close(); $in.Close(); $res.Close()
  }
  function Run($exe, $argline, $err) {
    $p = New-Proc $exe $argline $true
    $o = $p.StandardOutput.ReadToEndAsync(); $e = $p.StandardError.ReadToEndAsync()  # читаем параллельно, чтобы не зависло
    $p.WaitForExit()
    if ($p.ExitCode -ne 0) { throw "$err $(($e.Result.Trim() -split "`n" | Select-Object -Last 2) -join ' ')" }
  }
  try {
    P 1 'Копирую файлы программы…'
    Get-Process pythonw -ErrorAction SilentlyContinue | Where-Object { $_.Path -like "$rt\*" } | Stop-Process -Force
    # переезд со старого названия (Narezchik / «Нарезчик»): ключи YouTube и паузы переносим, остальное чистим
    $old = Join-Path $env:LOCALAPPDATA 'Narezchik'
    if ((Test-Path $old) -and -not (Test-Path $dst)) {
      Get-Process pythonw -ErrorAction SilentlyContinue | Where-Object { $_.Path -like "$old\*" } | Stop-Process -Force
      New-Item -ItemType Directory -Force $dst | Out-Null
      foreach ($n in 'client_secret.json', 'token.json', 'paused.json') { if (Test-Path "$old\$n") { Copy-Item "$old\$n" $dst } }
      Remove-Item $old -Recurse -Force -ErrorAction SilentlyContinue
    }
    $ov = Join-Path $env:USERPROFILE 'Videos\Нарезчик'
    if ((Test-Path $ov) -and -not (Test-Path (Join-Path $env:USERPROFILE 'Videos\clipper_surok'))) { Rename-Item $ov 'clipper_surok' }
    foreach ($dir in @([Environment]::GetFolderPath('Desktop'), [Environment]::GetFolderPath('Programs'))) { Remove-Item "$dir\Нарезчик.lnk" -ErrorAction SilentlyContinue }
    New-Item -ItemType Directory -Force $dst | Out-Null
    if ($src.TrimEnd('\') -ne $dst) { Copy-Item "$src\*" $dst -Recurse -Force }
    if (-not (Test-Path $py)) {
      Remove-Item $rt -Recurse -Force -ErrorAction SilentlyContinue
      $zip = Join-Path $env:TEMP 'py-embed.zip'
      Get-File 'https://www.python.org/ftp/python/3.12.8/python-3.12.8-embed-amd64.zip' $zip 3 12 'Скачиваю Python'
      [IO.Compression.ZipFile]::ExtractToDirectory($zip, $rt)
      (Get-Content "$rt\python312._pth") -replace '^#import site', 'import site' | Set-Content "$rt\python312._pth"
      Get-File 'https://bootstrap.pypa.io/get-pip.py' "$rt\get-pip.py" 12 14 'Скачиваю установщик pip'
      P -1 'Настраиваю Python…'
      Run $py "`"$rt\get-pip.py`" --no-warn-script-location" 'Не удалось настроить pip:'
    }
    P -1 'Устанавливаю библиотеки и ffmpeg (около 40 МБ)…'
    Run $py "-m pip install -q --no-warn-script-location -U -r `"$dst\requirements.txt`"" 'Не удалось установить библиотеки:'
    Remove-Item "$dst\ffmpeg" -Recurse -Force -ErrorAction SilentlyContinue  # старый способ, больше не нужен
    P 97 'Создаю ярлыки…'
    foreach ($dir in @([Environment]::GetFolderPath('Desktop'), [Environment]::GetFolderPath('Programs'))) {
      $s = (New-Object -ComObject WScript.Shell).CreateShortcut("$dir\clipper_surok.lnk")
      $s.TargetPath = "$rt\pythonw.exe"; $s.Arguments = "`"$dst\app.py`""; $s.WorkingDirectory = $dst
      $s.IconLocation = "$dst\icon.ico"; $s.Description = 'clipper_surok стримов'; $s.Save()
    }
    P 100 'готово'; [IO.File]::AppendAllText($Log, "DONE|`n")
  } catch { [IO.File]::AppendAllText($Log, "ERR|$_`n") }
  exit
}

# ---------- окно установки ----------
Add-Type -Name Win -Namespace Native -MemberDefinition '[DllImport("kernel32.dll")] public static extern bool FreeConsole();'
[void][Native.Win]::FreeConsole()  # отцепляем консоль: окна cmd/PowerShell не будет ни в каком терминале
Add-Type -AssemblyName System.Windows.Forms
[Windows.Forms.Application]::EnableVisualStyles()
$log = Join-Path $env:TEMP 'clipper_surok-setup.log'
Remove-Item $log -ErrorAction SilentlyContinue
$w = New-Proc $ps "-NoProfile -NonInteractive -ExecutionPolicy Bypass -File `"$PSCommandPath`" -Worker -Log `"$log`"" $false

$f = New-Object Windows.Forms.Form
$f.Text = 'Установка: clipper_surok'; $f.ClientSize = '460,150'; $f.StartPosition = 'CenterScreen'
$f.FormBorderStyle = 'FixedDialog'; $f.MaximizeBox = $false
function Col($h) { [Drawing.ColorTranslator]::FromHtml($h) }
$f.BackColor = Col '#1e1f22'
$l = New-Object Windows.Forms.Label; $l.Location = '20,20'; $l.Size = '420,40'; $l.Text = 'Подготовка…'; $l.ForeColor = Col '#e9e7e4'
$track = New-Object Windows.Forms.Panel; $track.Location = '20,70'; $track.Size = '420,14'; $track.BackColor = Col '#3c3f45'
$fill = New-Object Windows.Forms.Panel; $fill.Height = 14; $fill.Width = 0; $fill.BackColor = Col '#b8733a'
$track.Controls.Add($fill)
$ok = New-Object Windows.Forms.Button; $ok.Location = '290,108'; $ok.Size = '150,30'; $ok.Visible = $false
$ok.FlatStyle = 'Flat'; $ok.FlatAppearance.BorderSize = 0; $ok.BackColor = Col '#a0622d'; $ok.ForeColor = Col '#ffffff'
$f.Controls.AddRange(@($l, $track, $ok))

$script:tgt = 0.0; $script:cur = 0.0; $script:marq = $true; $script:ph = 0.0; $script:k = 0
$t = New-Object Windows.Forms.Timer; $t.Interval = 30
$t.Add_Tick({
  $tw = $track.Width
  if ($script:marq) {  # время неизвестно: коричневый бегунок ходит туда-сюда
    $script:ph += 0.06; $fill.Width = [int]($tw * 0.3)
    $fill.Left = [int](($tw - $fill.Width) * (0.5 + 0.5 * [Math]::Sin($script:ph)))
  } else {             # известный процент: полоса плавно догоняет значение
    $script:cur += ($script:tgt - $script:cur) * 0.1; $fill.Left = 0; $fill.Width = [int]($tw * $script:cur / 100)
  }
  $script:k++
  if ($script:k % 10 -ne 0) { return }
  $line = Get-Content $log -Tail 1 -Encoding UTF8 -ErrorAction SilentlyContinue
  $p = if ($line) { $line -split '\|', 2 } else { @('', '') }
  if ($p[0] -eq 'DONE') {
    $script:marq = $false; $script:tgt = 100
    $l.Text = 'Готово! Ярлык «clipper_surok» появился на рабочем столе и в меню «Пуск».'
    $ok.Text = 'Открыть clipper_surok'; $ok.Visible = $true
  } elseif ($p[0] -eq 'ERR' -or ($w.HasExited -and $p[0] -ne 'DONE')) {
    $script:marq = $false; $script:tgt = 0; $script:cur = 0; $script:failed = $true
    $l.ForeColor = Col '#ff6b5e'; $l.Text = "Ошибка установки. $($p[1])"; $ok.Text = 'Закрыть'; $ok.Visible = $true
  } elseif ($p[0] -ne '') {
    $n = [int]$p[0]
    if ($n -lt 0) { $script:marq = $true } else { $script:marq = $false; $script:tgt = [Math]::Min(100, $n) }
    $l.Text = $p[1]
  }
})
$ok.Add_Click({
  if (-not $script:failed) { Start-Process "$rt\pythonw.exe" -ArgumentList "`"$dst\app.py`"" -WorkingDirectory $dst }
  $f.Close()
})
$f.Add_FormClosing({ if (-not $w.HasExited) { [void](New-Proc "$env:SystemRoot\System32\taskkill.exe" "/PID $($w.Id) /T /F" $false) } })
$t.Start()
[void]$f.ShowDialog()
