Get-CimInstance Win32_Process -Filter "Name = 'python.exe'" |
    Where-Object { $_.CommandLine -like '*analyse_saved*' -or $_.CommandLine -like '*live_game_check*' -or $_.CommandLine -like '*live_check*' } |
    ForEach-Object {
        "killing $($_.ProcessId)"
        Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
    }
Get-CimInstance Win32_Process -Filter "Name = 'python.exe'" |
    Select-Object ProcessId, @{n = 'Cmd'; e = { $_.CommandLine.Substring(0, [Math]::Min(90, $_.CommandLine.Length)) } } |
    Format-Table -AutoSize
