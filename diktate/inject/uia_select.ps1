# Select the text Diktate typed, through UI Automation rather than arrow keys.
#
# Arrow-key selection relies on the keyboard focus being back in the right text box. In
# apps built from several web views (the Claude desktop app has three) it sometimes is
# not, the keystrokes select nothing, and the correction ends up on the clipboard. This
# finds the editable that ends with the text, focuses it and selects exactly that text.
#
# Input:  -Hwnd <top-level window>; stdin = the text, base64 of UTF-8.
# Output: one JSON line {ok, selected_b64, focus_before, reason}.
param([long]$Hwnd)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
$A = [System.Windows.Automation.AutomationElement]
$TP = [System.Windows.Automation.TextPattern]

function Out-Result($ok, $selected, $before, $reason) {
    # Base64, because the console code page would turn Hebrew into question marks.
    $b64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes([string]$selected))
    [Console]::Out.WriteLine((@{ ok = $ok; selected_b64 = $b64; focus_before = $before; reason = $reason } | ConvertTo-Json -Compress))
    exit 0
}
function Norm([string]$s) { ($s -replace "`r`n", "`n" -replace [char]0xA0, ' ').Trim() }
function Describe($e) {
    if (-not $e) { return '(none)' }
    try { $c = $e.Current; return "$($c.ControlType.ProgrammaticName) '$($c.Name)' pid=$($c.ProcessId)" } catch { return '(gone)' }
}

try {
    $raw = [Console]::In.ReadToEnd().Trim()
    $want = Norm ([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($raw)))
    $root = $A::FromHandle([IntPtr]$Hwnd)
    $focused = $A::FocusedElement
    $before = Describe $focused

    $cond = New-Object System.Windows.Automation.AndCondition(
        (New-Object System.Windows.Automation.PropertyCondition($A::ControlTypeProperty, [System.Windows.Automation.ControlType]::Edit)),
        (New-Object System.Windows.Automation.PropertyCondition($A::IsTextPatternAvailableProperty, $true)))
    $checked = 0; $seen = @()
    # The first question a Chromium app is ever asked through UI Automation switches its
    # accessibility tree on, and the page content fills in a moment later. So look again
    # before concluding the text is not there.
    for ($round = 0; $round -lt 4; $round++) {
        if ($round) { Start-Sleep -Milliseconds 400 }
        $candidates = New-Object System.Collections.ArrayList
        if ($focused -and $focused.Current.ProcessId -eq $root.Current.ProcessId) { [void]$candidates.Add($focused) }
        foreach ($e in $root.FindAll([System.Windows.Automation.TreeScope]::Descendants, $cond)) { [void]$candidates.Add($e) }
        foreach ($e in $candidates) {
            $p = $null
            if (-not $e.TryGetCurrentPattern($TP::Pattern, [ref]$p)) { continue }
            $checked++
            $text = Norm ($p.DocumentRange.GetText(-1))
            if ($env:DIKTATE_UIA_DEBUG) { [Console]::Error.WriteLine("candidate: " + $text.Substring([Math]::Max(0, $text.Length - 60))) }
            if (-not $text.EndsWith($want)) { continue }
            $e.SetFocus()
            Start-Sleep -Milliseconds 120
            # Find the end of the text, then stretch the range back over the rest: a
            # search for several hundred characters is more than some apps handle.
            $tail = if ($want.Length -gt 60) { $want.Substring($want.Length - 60) } else { $want }
            $range = $p.DocumentRange.FindText($tail, $true, $false)
            if (-not $range) { Out-Result $false '' $before 'text found but could not be located as a range' }
            if ($want.Length -gt $tail.Length) {
                [void]$range.MoveEndpointByUnit([System.Windows.Automation.Text.TextPatternRangeEndpoint]::Start,
                    [System.Windows.Automation.Text.TextUnit]::Character, -($want.Length - $tail.Length))
            }
            $range.Select()
            Start-Sleep -Milliseconds 80
            $sel = $p.GetSelection()
            $got = if ($sel.Length) { $sel[0].GetText(-1) } else { '' }
            Out-Result $true $got $before ''
        }
    }
    Out-Result $false '' $before "no text box in the window ends with the dictated text ($checked checked)"
} catch {
    Out-Result $false '' '' ("error: " + $_.Exception.Message)
}
