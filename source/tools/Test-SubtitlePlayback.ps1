#Requires -Version 7.4
$ErrorActionPreference='Stop'
. (Join-Path $PSScriptRoot '..\ControlCenter\runtime\Control.ps1') -Library
$lab='D:\AVBD-DownloaderLab\XunleiBridge\Library'
$vid=Join-Path $lab 'AVBD Subtitle Evaluation\Sintel Evaluation.mp4'
$sub=[IO.Path]::ChangeExtension($vid,'.AI.zh-CN.srt')
if(![IO.File]::Exists($sub)){throw 'The validated isolated subtitle is not available'}
$settings.libraryRoot=$lab
$stateRoot='D:\AVBD-DownloaderLab\IntakeMeasure\subtitle-playback'
$stateLog=Join-Path $stateRoot 'logs'
[void][IO.Directory]::CreateDirectory($stateLog)
$stateFile=Join-Path $stateRoot 'library-refresh.json'
$entry=@{id='lab';path=$vid;subtitles=@()}
$before=@(Confirm-LibraryEntries @($entry))
if($before.Count -ne 1 -or "$($before[0].item)" -notmatch '^\d+$'){throw 'Expected one indexed lab video'}
$id=$before[0].item
$entry.subtitles=@($sub)
$verified=@(Confirm-LibraryEntries @($entry))
if($verified.Count -eq 0){
    $reply=Request-Emby "/Items/$id/Refresh?Recursive=false&MetadataRefreshMode=ValidationOnly&ImageRefreshMode=ValidationOnly&ReplaceAllMetadata=false&ReplaceAllImages=false" 'POST'
    if($reply.StatusCode -notin 200,204){throw "Item refresh failed: $($reply.StatusCode)"}
    for($attempt=0;$attempt -lt 10;$attempt++){
        Start-Sleep -Milliseconds 700
        $verified=@(Confirm-LibraryEntries @($entry))
        if($verified.Count -eq 1){break}
    }
}
if($verified.Count -and $verified[0].item -ne $id){throw 'Item identity changed during refresh'}
if($verified.Count -ne 1){throw 'Emby did not report the expected exact video and external subtitle'}
$id=$verified[0].item
if("$id" -notmatch '^\d+$'){throw 'No unique item ID'}
$film=((Request-Emby "/Items?Ids=$id&Fields=Path,MediaSources,MediaStreams").Content | ConvertFrom-Json).Items | Select-Object -First 1
$source=@($film.MediaSources | Where-Object Path -eq $vid)
if($source.Count -ne 1){throw 'Media source is ambiguous'}
$track=@($source[0].MediaStreams | Where-Object {$_.Path -eq $sub -and $_.IsExternal -and $_.Type -eq 'Subtitle'})
if($track.Count -ne 1){throw 'Subtitle stream is ambiguous'}
$body=@{item=$id; source=$source[0].Id; track=$track[0].Index; path=$vid;headers=(Get-EmbyHeaders)}
try{
    $body | ConvertTo-Json -Compress | & python.exe -B (Join-Path $PSScriptRoot 'verify_subtitle_playback.py')
    if($LASTEXITCODE){throw 'Playback evidence incomplete'}
}finally{$body.headers.Clear()}
