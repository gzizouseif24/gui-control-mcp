# Tiny WinForms window used as a safe target by smoke_background.py.
# Usage: powershell -NoProfile -File bg_target_app.ps1 <log file>
# Clicking the button appends 'clicked' to the log; selecting a list item appends 'selected:<item>'.
param([string]$Log)
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
$f = New-Object Windows.Forms.Form
$f.Text = 'GUI-MCP background test target'
$f.StartPosition = 'Manual'; $f.Location = New-Object Drawing.Point(300, 300)
$f.ClientSize = New-Object Drawing.Size(420, 220)
$f.BackColor = [Drawing.Color]::FromArgb(43, 108, 176)
$b = New-Object Windows.Forms.Button
$b.Text = 'Press me'; $b.Name = 'PressMe'; $b.Location = New-Object Drawing.Point(20, 30); $b.Size = New-Object Drawing.Size(150, 40)
$b.BackColor = [Drawing.Color]::WhiteSmoke
$b.Add_Click({ Add-Content -Path $Log -Value 'clicked' })
$l = New-Object Windows.Forms.ListBox
$l.Location = New-Object Drawing.Point(220, 30); $l.Size = New-Object Drawing.Size(180, 150)
[void]$l.Items.AddRange(@('Pumps', 'Process', 'Valves'))
$l.Add_SelectedIndexChanged({ Add-Content -Path $Log -Value ('selected:' + $l.SelectedItem) })
$f.Controls.Add($b); $f.Controls.Add($l)
[void]$f.ShowDialog()
