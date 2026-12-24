param([switch]$TestAudio)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Speech
$culture = [Globalization.CultureInfo]::GetCultureInfo('en-US')
$engine = [System.Speech.Recognition.SpeechRecognitionEngine]::new($culture)
$spec = Get-Content -Raw (Join-Path $PSScriptRoot 'nandi_wake.json') | ConvertFrom-Json

$phrases = [Collections.Generic.List[string]]::new()
foreach ($prefix in $spec.wake) {
    $phrases.Add($prefix)
}
foreach ($cmdList in $spec.commands.PSObject.Properties.Value) {
    foreach ($phrase in $cmdList) {
        foreach ($prefix in $spec.wake) {
            $phrases.Add("$prefix $phrase")
        }
    }
}

$grammar = [System.Speech.Recognition.GrammarBuilder]::new()
$grammar.Culture = $culture
$grammar.Append([System.Speech.Recognition.Choices]::new($phrases.ToArray()))
$engine.LoadGrammar([System.Speech.Recognition.Grammar]::new($grammar))

try {
    if ($TestAudio) {
        $voice = [System.Speech.Synthesis.SpeechSynthesizer]::new()
        foreach ($text in 'hey nandi', 'hey nandi open chrome', 'hey nandi volume up', 'what time is it', 'open notepad') {
            $stream = [IO.MemoryStream]::new()
            $voice.SetOutputToWaveStream($stream)
            $voice.Speak($text)
            $voice.SetOutputToNull()
            $stream.Position = 0
            $engine.SetInputToWaveStream($stream)
            $r = $engine.Recognize()
            if ($null -ne $r) {
                Write-Output ("{0} => {1} ({2:F3})" -f $text, $r.Text, $r.Confidence)
            } else {
                Write-Output ("{0} => <no match>" -f $text)
            }
            $engine.SetInputToNull()
            $stream.Dispose()
        }
        $voice.Dispose()
        exit 0
    }

    $engine.SetInputToDefaultAudioDevice()
    [Console]::WriteLine('READY')
    while ($true) {
        $r = $engine.Recognize([TimeSpan]::FromSeconds(5))
        if ($null -ne $r) {
            if ($r.Confidence -ge 0.80) {
                [Console]::WriteLine("HEARD $($r.Confidence.ToString('F2')) $($r.Text)")
            } elseif ($r.Confidence -ge 0.68) {
                [Console]::WriteLine("UNSURE $($r.Confidence.ToString('F2')) $($r.Text)")
            }
        }
    }
} finally {
    $engine.Dispose()
}
