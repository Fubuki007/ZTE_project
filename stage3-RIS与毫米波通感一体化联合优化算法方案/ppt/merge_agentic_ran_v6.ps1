param(
    [string]$BasePpt = "",
    [string]$OutPpt = ""
)
$ErrorActionPreference = "Stop"

$base = $PSScriptRoot
$build = Join-Path $base ".build-agentic-20261130"
New-Item -ItemType Directory -Force -Path $build | Out-Null

if (-not $BasePpt) {
    $BasePpt = Join-Path $base "deliverables\RIS_通感一体化_定位全流程_结果补充_20261125_v5_通俗汇报版.pptx"
}
if (-not $OutPpt) {
    $OutPpt = Join-Path $base "deliverables\RIS_通感一体化_定位全流程_结果补充_20261130_v6_Agentic_AI_RAN_通俗汇报版.pptx"
}
$appendix = Join-Path $build "appendix_agentic_ran_20261130.pptx"
if (-not (Test-Path -LiteralPath $BasePpt)) { throw "Base PPT not found: $BasePpt" }
if (-not (Test-Path -LiteralPath $appendix)) { throw "Appendix PPT not found: $appendix" }

$afterDir = Join-Path $build "after_v6"
$candidate = Join-Path $build "v6_merged_candidate.pptx"
if (Test-Path -LiteralPath $candidate) { Remove-Item -LiteralPath $candidate -Force }

$app = New-Object -ComObject PowerPoint.Application
$deck = $null
try {
    $deck = $app.Presentations.Open($BasePpt, -1, 0, 0)
    $origCount = $deck.Slides.Count
    $deck.SaveAs($candidate, 24)
    $inserted = $deck.Slides.InsertFromFile($appendix, $origCount)
    if ($inserted -ne 7 -or $deck.Slides.Count -ne ($origCount + 7)) {
        throw "InsertFromFile mismatch: orig=$origCount inserted=$inserted total=$($deck.Slides.Count)"
    }
    $deck.Save()
    $deck.Close()
    $deck = $null

    Copy-Item -LiteralPath $candidate -Destination $OutPpt -Force

    if (Test-Path -LiteralPath $afterDir) { Remove-Item -LiteralPath $afterDir -Recurse -Force }
    New-Item -ItemType Directory -Force -Path $afterDir | Out-Null
    $deck = $app.Presentations.Open($OutPpt, -1, 0, 0)
    $deck.Export($afterDir, "PNG", 1280, 720)

    $overflow = @()
    for ($i = ($origCount + 1); $i -le $deck.Slides.Count; $i++) {
        foreach ($shape in $deck.Slides.Item($i).Shapes) {
            if ($shape.HasTextFrame -eq -1 -and $shape.TextFrame2.HasText -eq -1) {
                $boundH = $shape.TextFrame2.TextRange.BoundHeight
                if ($boundH -gt ($shape.Height + 3.0)) {
                    $txt = ($shape.TextFrame2.TextRange.Text -replace "\r|\n", " ")
                    $overflow += [PSCustomObject]@{
                        Slide = $i
                        Shape = $shape.Name
                        BoxHeightPt = [math]::Round($shape.Height, 2)
                        TextHeightPt = [math]::Round($boundH, 2)
                        Snippet = $txt.Substring(0, [math]::Min(65, $txt.Length))
                    }
                }
            }
        }
    }
    $overflowPath = Join-Path $build "text_overflow_v6.json"
    $overflow | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath $overflowPath -Encoding utf8

    $sha = (Get-FileHash -LiteralPath $OutPpt -Algorithm SHA256).Hash
    [PSCustomObject]@{
        OutPpt = $OutPpt
        OrigSlides = $origCount
        Inserted = $inserted
        TotalSlides = $deck.Slides.Count
        TextOverflowCount = $overflow.Count
        OverflowDetails = $overflow
        Sha256 = $sha
        AfterDir = $afterDir
    } | ConvertTo-Json -Depth 4
} finally {
    if ($deck) { $deck.Close() }
    if ($app.Presentations.Count -eq 0) { $app.Quit() }
}
