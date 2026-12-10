#Requires -Version 7.4
param([ValidateSet('Run','Status','Pause','Resume','Skip')][string]$Action='Run')
$ErrorActionPreference='Stop'
$root='D:\Applications\AVBD-AI'
$python=Join-Path $root 'venv\Scripts\python.exe'
$reference=Join-Path $root 'reference'
$pause=Join-Path $root 'pause-subtitles.flag'
$skip=Join-Path $root 'skip-subtitle-trial.flag'
$flagContent='AVBD isolated subtitle experiment'
if (!(Test-Path -LiteralPath $python)) { throw '实验环境尚未就绪。' }
if ($Action -in 'Pause','Skip') {
    $file=if ($Action -eq 'Pause') {$pause} else {$skip}
    if (![IO.File]::Exists($file)) {[IO.File]::WriteAllText($file,$flagContent)}
    Write-Output '已登记。当前小批次结束后释放模型，已校验的字幕和进度可保留。'
    return
}
if ($Action -eq 'Resume') {
    foreach ($flag in $pause,$skip) {
        if ([IO.File]::Exists($flag) -and [IO.File]::ReadAllText($flag) -ceq $flagContent) {[IO.File]::Delete($flag)}
    }
}
if ($Action -eq 'Status') {
    foreach ($name in 'turbo-asr','large-v3-asr','turbo-continuous','large-v3-continuous','asr-translation-playback-trial','emby-playback') {
        [pscustomobject]@{Test=$name; HasResult=[IO.File]::Exists((Join-Path $reference "$name.json"))}
    }
    return
}
$lock=[IO.File]::Open((Join-Path $root 'experiment.lock'),'OpenOrCreate','ReadWrite','None')
try {
    $gate=& $python -B (Join-Path $PSScriptRoot 'subtitle_availability.py') $root
    if($LASTEXITCODE -eq 20){Write-Output $gate;return}
    if($LASTEXITCODE){throw '无法核实工作台与游戏状态。'}
    foreach ($model in 'turbo','large-v3') {
        if ([IO.File]::Exists($skip) -or [IO.File]::Exists($pause)) {return}
        $result=Join-Path $reference "$model-asr.json"
        if (Test-Path $result) {
            $prior=Get-Content $result -Raw | ConvertFrom-Json
            $expected=@((Get-Content (Join-Path $reference 'ja-expanded.json') -Raw | ConvertFrom-Json)).Count+8
            if($prior.evaluation -and $prior.records.Count -eq $expected -and !@($prior.records|Where-Object {!$_.bounds}).Count){continue}
        }
        if (!(Test-Path -LiteralPath (Join-Path $root "models\$model\model.bin"))) {throw "$model 仍待下载和校验。"}
        & $python -B (Join-Path $PSScriptRoot 'subtitle_benchmark.py') $root $model
        if ($LASTEXITCODE) {throw "$model 已暂缓或执行失败。"}
    }
    if ([IO.File]::Exists($pause) -or [IO.File]::Exists($skip)) {return}
    foreach ($model in 'turbo','large-v3') {
        if (!(Test-Path (Join-Path $reference "$model-continuous.json"))) {
            & $python -B (Join-Path $PSScriptRoot 'subtitle_continuous.py') $model
            if($LASTEXITCODE){throw '连续影片识别未完成。'}
        }
    }
    & $python -B (Join-Path $PSScriptRoot 'subtitle_trial.py') --asr-playback
    if ($LASTEXITCODE) {throw '翻译实验已暂缓或执行失败。'}
    if (!(Test-Path (Join-Path $reference 'asr-translation-playback-trial.json'))) {throw '缺少本次实验字幕生成凭据。'}
    & (Join-Path $PSScriptRoot 'Test-SubtitlePlayback.ps1')
} finally {$lock.Dispose()}
