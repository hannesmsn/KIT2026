# Mux a silent video and a WAV into one compact MP4 (H.264 + AAC) with Windows' own
# media engine (Windows.Media.Editing), since this laptop has no ffmpeg.
#
#   powershell -ExecutionPolicy Bypass -File tools/video_render.ps1 -Video in.mp4 -Audio in.wav -Out out.mp4 [-VideoKbps 4000]
#
# The video is re-encoded at -VideoKbps (1920x1080, 30 fps), the audio as AAC 192 kbit/s.
param(
    [Parameter(Mandatory = $true)][string]$Video,
    [Parameter(Mandatory = $true)][string]$Audio,
    [Parameter(Mandatory = $true)][string]$Out,
    [int]$VideoKbps = 4000,
    [int]$Width = 1920,
    [int]$Height = 1080
)
$ErrorActionPreference = "Stop"
Add-Type -AssemblyName System.Runtime.WindowsRuntime

$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
        $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
        $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
$asTaskProgress = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
        $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
        $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperationWithProgress`2' })[0]
$asTaskAction = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
        $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
        $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncAction' })[0]

function Await($op, [Type]$resultType) {
    $t = $asTaskGeneric.MakeGenericMethod($resultType).Invoke($null, @($op))
    $t.Wait(-1) | Out-Null
    return $t.Result
}
function AwaitProgress($op, [Type]$resultType, [Type]$progressType) {
    $t = $asTaskProgress.MakeGenericMethod($resultType, $progressType).Invoke($null, @($op))
    $t.Wait(-1) | Out-Null
    return $t.Result
}

[void][Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime]
[void][Windows.Media.Editing.MediaComposition, Windows.Media.Editing, ContentType = WindowsRuntime]
[void][Windows.Media.MediaProperties.MediaEncodingProfile, Windows.Media.MediaProperties, ContentType = WindowsRuntime]
[void][Windows.Media.Transcoding.TranscodeFailureReason, Windows.Media.Transcoding, ContentType = WindowsRuntime]

$vFile = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync((Resolve-Path $Video).Path)) ([Windows.Storage.StorageFile])
$aFile = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync((Resolve-Path $Audio).Path)) ([Windows.Storage.StorageFile])
$outDir = Split-Path -Parent ([System.IO.Path]::GetFullPath($Out))
$outName = Split-Path -Leaf $Out
$folder = Await ([Windows.Storage.StorageFolder]::GetFolderFromPathAsync($outDir)) ([Windows.Storage.StorageFolder])
$oFile = Await ($folder.CreateFileAsync($outName, [Windows.Storage.CreationCollisionOption]::ReplaceExisting)) ([Windows.Storage.StorageFile])

$comp = New-Object Windows.Media.Editing.MediaComposition
$clip = Await ([Windows.Media.Editing.MediaClip]::CreateFromFileAsync($vFile)) ([Windows.Media.Editing.MediaClip])
[System.Collections.Generic.ICollection[Windows.Media.Editing.MediaClip]].GetMethod("Add").Invoke($comp.Clips, @($clip)) | Out-Null
$bg = Await ([Windows.Media.Editing.BackgroundAudioTrack]::CreateFromFileAsync($aFile)) ([Windows.Media.Editing.BackgroundAudioTrack])
[System.Collections.Generic.ICollection[Windows.Media.Editing.BackgroundAudioTrack]].GetMethod("Add").Invoke($comp.BackgroundAudioTracks, @($bg)) | Out-Null

$profile = [Windows.Media.MediaProperties.MediaEncodingProfile]::CreateMp4([Windows.Media.MediaProperties.VideoEncodingQuality]::HD1080p)
$profile.Video.Width = $Width
$profile.Video.Height = $Height
$profile.Video.Bitrate = $VideoKbps * 1000
$profile.Video.FrameRate.Numerator = 30
$profile.Video.FrameRate.Denominator = 1
$profile.Audio.Bitrate = 192000
$profile.Audio.SampleRate = 48000
$profile.Audio.ChannelCount = 2

$op = $comp.RenderToFileAsync($oFile, [Windows.Media.Editing.MediaTrimmingPreference]::Precise, $profile)
$res = AwaitProgress $op ([Windows.Media.Transcoding.TranscodeFailureReason]) ([double])
Write-Output ("render: {0} -> {1} ({2:N1} MB)" -f $res, $Out, ((Get-Item $Out).Length / 1MB))
