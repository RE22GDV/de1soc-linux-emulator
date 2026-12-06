# Повне збирання емулятора DE1-SoC (потрібні Docker Desktop і WSL Ubuntu-22.04).
#   .\build\build_all.ps1            усе по черзі
#   .\build\build_all.ps1 rootfs     лише образ SD-картки й встановлення в WSL
#   .\build\build_all.ps1 install    лише встановлення вже зібраного в WSL
# Великі файли лишаються в томі Docker «lr7build» і в ~/de1soc-emu у WSL, не в OneDrive.
param([string]$Step = 'all')
# PowerShell 5.1 вважає помилкою будь-який вивід docker у stderr, тому лише коди завершення
$ErrorActionPreference = 'Continue'
$Src = Split-Path -Parent $PSScriptRoot
# не в AppData: Claude Desktop (MSIX) перенаправляє туди записи своїх процесів, і WSL їх не бачить
$Tmp = Join-Path $env:USERPROFILE '.de1soc-emu-build'
New-Item -ItemType Directory -Force $Tmp | Out-Null

function Invoke-Checked([string]$what, [scriptblock]$cmd) {
    Write-Host "== $what"
    & $cmd | ForEach-Object { Write-Host $_ }
    if ($LASTEXITCODE -ne 0) { throw "$what — помилка (код $LASTEXITCODE)" }
}

# Шлях Windows -> шлях у WSL (лише для латинських шляхів: кирилицю PowerShell 5.1 псує)
function ConvertTo-WslPath([string]$p) {
    '/mnt/' + $p.Substring(0, 1).ToLower() + ($p.Substring(2) -replace '\\', '/')
}

if ($Step -in 'all', 'image') {
    Invoke-Checked 'образ середовища збирання' { docker build -q -f "$Src\docker\Dockerfile.build" -t lr7-build "$Src\docker" }
    docker volume create lr7build | Out-Null
}
if ($Step -in 'all', 'qemu') {
    Invoke-Checked 'QEMU з периферією DE1-SoC' { docker run --rm -v lr7build:/build -v "${Src}:/src:ro" lr7-build bash /src/build/build_qemu.sh }
}
if ($Step -in 'all', 'kernel') {
    Invoke-Checked 'ядро Linux' { docker run --rm -v lr7build:/build -v "${Src}:/src:ro" lr7-build bash /src/build/build_kernel.sh }
}
if ($Step -in 'all', 'rootfs') {
    cmd /c "docker rm -f lr7-rootfs >nul 2>&1"
    Invoke-Checked 'Debian armhf для SD-картки' {
        docker run --platform linux/arm/v7 --name lr7-rootfs -v lr7build:/build -v "${Src}:/src:ro" arm32v7/debian:bookworm bash /src/rootfs/provision.sh
    }
    Invoke-Checked 'вивантаження файлової системи' { docker export -o "$Tmp\rootfs.tar" lr7-rootfs }
    docker rm lr7-rootfs | Out-Null
    Invoke-Checked 'образ SD-картки' { docker run --rm -v lr7build:/build -v "${Tmp}:/in" -v "${Src}:/src:ro" lr7-build bash /src/build/make_sd_image.sh }
    Remove-Item "$Tmp\rootfs.tar"
}
if ($Step -in 'all', 'rootfs', 'install') {
    Invoke-Checked 'копіювання для WSL' { docker run --rm -v lr7build:/build -v "${Tmp}:/out" lr7-build cp /build/out/de1soc-emu-runtime.tar.gz /out/ }
    # шлях до репозиторію містить кирилицю, тому start_emu.sh іде через проміжну теку
    Copy-Item -LiteralPath (Join-Path $Src 'run\start_emu.sh') -Destination (Join-Path $Tmp 'start_emu.sh') -Force
    $w = ConvertTo-WslPath $Tmp
    Invoke-Checked 'встановлення в WSL (~/de1soc-emu)' {
        wsl -d Ubuntu-22.04 -- bash -c "mkdir -p ~/de1soc-emu && rm -rf ~/de1soc-emu/runtime && tar -xzSf '$w/de1soc-emu-runtime.tar.gz' -C ~/de1soc-emu && sed 's/\r$//' '$w/start_emu.sh' > ~/de1soc-emu/start_emu.sh && chmod +x ~/de1soc-emu/start_emu.sh && du -sh ~/de1soc-emu/runtime && ls ~/de1soc-emu/runtime"
    }
}
Write-Host 'готово'
