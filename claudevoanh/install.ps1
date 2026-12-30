param([switch]$NoPause)

$ErrorActionPreference = 'Continue'
$Root = $PSScriptRoot
$Failures = @()

function Write-Step([string]$Message) {
    Write-Host "" -ForegroundColor DarkGray
    Write-Host "=== $Message ===" -ForegroundColor Cyan
}

function Write-Ok([string]$Message) {
    Write-Host "[OK] $Message" -ForegroundColor Green
}

function Write-Fail([string]$Message) {
    Write-Host "[ÉCHEC] $Message" -ForegroundColor Red
    $script:Failures += $Message
}

function Add-ToPathIfExists([string]$Directory) {
    if (Test-Path -LiteralPath $Directory) {
        $env:Path = $Directory + ';' + $env:Path
    }
}

function Invoke-Python {
    param([string]$Command, [string[]]$Arguments)
    if ($Command -eq 'py') {
        & py -3 @Arguments
    } else {
        & $Command @Arguments
    }
    return $LASTEXITCODE
}

function Test-PythonCommand {
    param([string]$Command)
    if (-not (Get-Command $Command -ErrorAction SilentlyContinue)) { return $false }
    $code = 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)'
    Invoke-Python $Command @('-c', $code) | Out-Null
    return $LASTEXITCODE -eq 0
}

function Find-Python {
    foreach ($candidate in @('py', 'python', 'python3')) {
        if (Test-PythonCommand $candidate) { return $candidate }
    }
    $pythonRoot = Join-Path $env:LocalAppData 'Programs\Python'
    $installations = Get-ChildItem -LiteralPath $pythonRoot -Directory -ErrorAction SilentlyContinue | Sort-Object Name -Descending
    foreach ($installation in $installations) {
        $candidate = Join-Path $installation.FullName 'python.exe'
        if (Test-PythonCommand $candidate) { return $candidate }
    }
    return $null
}

function Test-NodeCommand {
    if (-not (Get-Command node -ErrorAction SilentlyContinue)) { return $false }
    $version = (& node -p 'process.versions.node') 2>$null
    if ($LASTEXITCODE -ne 0 -or -not $version) { return $false }
    $parts = $version -split '\.'
    $major = [int]$parts[0]
    $minor = [int]$parts[1]
    return ($major -gt 24 -or ($major -eq 24 -and $minor -ge 10))
}

function Invoke-Clone {
    param([string]$Url, [string]$Destination)
    if (Test-Path -LiteralPath $Destination) {
        Write-Ok "Dépôt déjà présent : $Destination"
        return
    }
    try {
        & git clone $Url $Destination
        if ($LASTEXITCODE -ne 0) { throw "git clone a échoué avec le code $LASTEXITCODE" }
        Write-Ok "Cloné : $Url"
    } catch {
        Write-Fail "Impossible de cloner $Url : $($_.Exception.Message)"
    }
}

function Install-HubExecutable {
    $hubDir = Join-Path $Root 'vendor\agnes-hub-go'
    $exe = Join-Path $hubDir 'agnes-hub-go.exe'
    if (Test-Path -LiteralPath $exe) {
        Write-Ok 'Exécutable agnes-hub-go déjà présent.'
        return
    }
    try {
        $release = Invoke-RestMethod -Uri 'https://api.github.com/repos/liem0352/agnes-hub-go/releases/latest' -Headers @{ Accept = 'application/vnd.github+json' } -UseBasicParsing
        $asset = $release.assets | Where-Object { $_.name -eq 'agnes-hub-go.exe' } | Select-Object -First 1
        if (-not $asset) { throw "L'asset agnes-hub-go.exe est introuvable dans la release $($release.tag_name)." }
        $expected = $null
        $checksumAsset = $release.assets | Where-Object { $_.name -eq 'SHA256SUMS.txt' } | Select-Object -First 1
        if ($checksumAsset) {
            $checksumText = Invoke-RestMethod -Uri $checksumAsset.browser_download_url -UseBasicParsing
            $line = ($checksumText -split '\r?\n' | Where-Object { $_ -match 'agnes-hub-go\.exe' } | Select-Object -First 1)
            if ($line) { $expected = ($line -split '\s+')[0] }
        }
        Invoke-WebRequest -Uri $asset.browser_download_url -OutFile $exe -UseBasicParsing
        if ($expected) {
            $actual = (Get-FileHash -LiteralPath $exe -Algorithm SHA256).Hash.ToLowerInvariant()
            if ($actual -ne $expected.ToLowerInvariant()) {
                Remove-Item -LiteralPath $exe -Force
                throw 'La somme SHA256 de agnes-hub-go.exe ne correspond pas.'
            }
        }
        Write-Ok 'Exécutable agnes-hub-go téléchargé et vérifié.'
    } catch {
        if (Test-Path -LiteralPath $exe) { Remove-Item -LiteralPath $exe -Force -ErrorAction SilentlyContinue }
        Write-Fail "Téléchargement du hub impossible : $($_.Exception.Message)"
    }
    if (-not (Test-Path -LiteralPath $exe)) {
        if (Get-Command go -ErrorAction SilentlyContinue) {
            Push-Location -LiteralPath $hubDir
            try {
                & go build -trimpath -o agnes-hub-go.exe .
                if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $exe)) {
                    throw "go build a échoué avec le code $LASTEXITCODE"
                }
                Write-Ok 'Exécutable agnes-hub-go compilé avec Go.'
            } catch {
                Write-Fail "Compilation du hub impossible : $($_.Exception.Message)"
            } finally {
                Pop-Location
            }
        } else {
            Write-Fail 'Ni exécutable Windows ni Go. Télécharge agnes-hub-go.exe depuis https://github.com/liem0352/agnes-hub-go/releases et place-le dans vendor/agnes-hub-go/.'
        }
    }
}

function Install-Harness {
    $harnessDir = Join-Path $Root 'vendor\agnes-harness'
    if (-not (Test-Path -LiteralPath (Join-Path $harnessDir 'package.json'))) {
        Write-Fail 'agnes-harness est absent ; le build AGH sera ignoré.'
        return
    }
    if (-not (Test-NodeCommand)) {
        Write-Host 'Node.js 24.10+ est requis. Tentative avec winget...' -ForegroundColor Yellow
        winget install OpenJS.NodeJS --accept-package-agreements --accept-source-agreements
        Add-ToPathIfExists (Join-Path $env:ProgramFiles 'nodejs')
    }
    if (-not (Test-NodeCommand)) {
        Write-Fail 'Node.js 24.10+ est introuvable. Installe-le depuis https://nodejs.org/ puis relance install.ps1.'
        return
    }
    Write-Ok "Node.js compatible : $(& node --version)"
    if (-not (Get-Command pnpm -ErrorAction SilentlyContinue)) {
        npm install -g pnpm@10.34.5
        if ($LASTEXITCODE -ne 0) {
            Write-Fail "Installation de pnpm impossible (code $LASTEXITCODE)."
            return
        }
    }
    Push-Location -LiteralPath $harnessDir
    try {
        if (Get-Command mise -ErrorAction SilentlyContinue) {
            & mise trust
            if ($LASTEXITCODE -ne 0) { throw "mise trust a échoué (code $LASTEXITCODE)" }
            & mise install
            if ($LASTEXITCODE -ne 0) { throw "mise install a échoué (code $LASTEXITCODE)" }
            & mise exec -- node tools/toolchain/run.mjs install --frozen-lockfile
            if ($LASTEXITCODE -ne 0) { throw "Installation des dépendances AGH a échoué (code $LASTEXITCODE)" }
            & mise exec -- node tools/toolchain/run.mjs --filter '@agnes/cli' build:local
            if ($LASTEXITCODE -ne 0) { throw "Build AGH a échoué (code $LASTEXITCODE)" }
        } else {
            & node tools/toolchain/run.mjs install --frozen-lockfile
            if ($LASTEXITCODE -ne 0) { throw "Installation des dépendances AGH a échoué (code $LASTEXITCODE). Pour le build source officiel, installe aussi mise." }
            & node tools/toolchain/run.mjs --filter '@agnes/cli' build:local
            if ($LASTEXITCODE -ne 0) { throw "Build AGH a échoué (code $LASTEXITCODE). Pour le build source officiel, installe aussi mise." }
        }
        Write-Ok 'Agnes Harness compilé.'
    } catch {
        Write-Fail $_.Exception.Message
    } finally {
        Pop-Location
    }
}

Push-Location -LiteralPath $Root
try {
    Write-Step 'Vérification de Python 3.10+'
    $pythonCommand = Find-Python
    if (-not $pythonCommand) {
        winget install Python.Python.3.12 --accept-package-agreements --accept-source-agreements
        $pythonCommand = Find-Python
    }
    if ($pythonCommand) {
        Write-Ok "Python compatible : $pythonCommand"
    } else {
        Write-Fail 'Python 3.10+ est requis. Télécharge-le depuis https://www.python.org/downloads/windows/.'
    }

    Write-Step 'Vérification de Git'
    if (Get-Command git -ErrorAction SilentlyContinue) {
        Write-Ok "Git : $(git --version)"
    } else {
        winget install Git.Git --accept-package-agreements --accept-source-agreements
        Add-ToPathIfExists (Join-Path $env:ProgramFiles 'Git\cmd')
        Add-ToPathIfExists (Join-Path ${env:ProgramFiles(x86)} 'Git\cmd')
        if (Get-Command git -ErrorAction SilentlyContinue) {
            Write-Ok "Git : $(git --version)"
        } else {
            Write-Fail 'Git est requis. Télécharge-le depuis https://git-scm.com/download/win.'
        }
    }

    Write-Step 'Création de l’arborescence'
    $directories = @('vendor', 'agents-src', 'workspace\subagents', 'workspace\agents', 'config', 'logs', 'tests', 'web\static')
    foreach ($directory in $directories) {
        New-Item -ItemType Directory -Force -Path (Join-Path $Root $directory) | Out-Null
    }
    Write-Ok 'Arborescence créée.'

    Write-Step 'Clonage des dépôts externes'
    Invoke-Clone 'https://github.com/liem0352/agnes-hub-go' (Join-Path $Root 'vendor\agnes-hub-go')
    Invoke-Clone 'https://github.com/AgnesAI-Labs/agnes-harness' (Join-Path $Root 'vendor\agnes-harness')
    Invoke-Clone 'https://github.com/Ralpberry-Labs/claude-code-agents' (Join-Path $Root 'agents-src\claude-code-agents')

    Write-Step 'Préparation d’agnes-hub-go'
    Install-HubExecutable

    Write-Step 'Préparation d’agnes-harness'
    Install-Harness

    Write-Step 'Copie des sous-agents'
    $agentsSource = Join-Path $Root 'agents-src\claude-code-agents\agents'
    $subagentsDestination = Join-Path $Root 'workspace\subagents'
    if (Test-Path -LiteralPath $agentsSource) {
        $agentFiles = @(Get-ChildItem -LiteralPath $agentsSource -Filter '*.md' -File)
        foreach ($agentFile in $agentFiles) {
            Copy-Item -LiteralPath $agentFile.FullName -Destination $subagentsDestination -Force
        }
        Write-Ok "$($agentFiles.Count) fichiers Markdown copiés dans workspace/subagents/."
    } else {
        Write-Fail 'Le dossier des agents sources est introuvable ; les personas externes ne seront pas copiés.'
    }

    Write-Step 'Création des configurations locales'
    $hubTemplate = Join-Path $Root 'config\hub.json'
    $hubLocal = Join-Path $Root 'config\hub.local.json'
    $harnessTemplate = Join-Path $Root 'config\harness.json'
    $harnessLocal = Join-Path $Root 'config\harness.local.json'
    $keysFile = Join-Path $Root 'config\keys.txt'
    if (-not (Test-Path -LiteralPath $hubLocal)) { Copy-Item -LiteralPath $hubTemplate -Destination $hubLocal }
    if (-not (Test-Path -LiteralPath $harnessLocal)) { Copy-Item -LiteralPath $harnessTemplate -Destination $harnessLocal }
    if (-not (Test-Path -LiteralPath $keysFile)) { New-Item -ItemType File -Path $keysFile | Out-Null }
    Write-Ok 'Fichiers locaux créés sans écraser les configurations existantes.'

    Write-Step 'Installation de l’environnement Python'
    if ($pythonCommand) {
        $venvDir = Join-Path $Root '.venv'
        $venvPython = Join-Path $venvDir 'Scripts\python.exe'
        try {
            if (-not (Test-Path -LiteralPath $venvPython)) {
                Invoke-Python $pythonCommand @('-m', 'venv', $venvDir) | Out-Null
                if ($LASTEXITCODE -ne 0) { throw "création de .venv impossible (code $LASTEXITCODE)" }
            }
            & $venvPython -m pip install --upgrade pip
            if ($LASTEXITCODE -ne 0) { throw "mise à jour de pip impossible (code $LASTEXITCODE)" }
            & $venvPython -m pip install -r (Join-Path $Root 'requirements.txt')
            if ($LASTEXITCODE -ne 0) { throw "installation des dépendances Python impossible (code $LASTEXITCODE)" }
            Write-Ok 'Environnement Python .venv prêt.'
        } catch {
            Write-Fail $_.Exception.Message
        }
    } else {
        Write-Fail 'Environnement Python non créé car Python 3.10+ est absent.'
    }
}
finally {
    Pop-Location
}

Write-Step 'Résumé'
if ($Failures.Count -eq 0) {
    Write-Ok 'Installation terminée sans erreur.'
} else {
    Write-Host "$($Failures.Count) étape(s) ont échoué. Les autres étapes ont été exécutées." -ForegroundColor Yellow
    $Failures | ForEach-Object { Write-Host " - $($_)" -ForegroundColor Yellow }
}
Write-Host ''
Write-Host 'Prochaines étapes :' -ForegroundColor Cyan
Write-Host '  1. Double-clique sur start.bat.'
Write-Host '  2. Ouvre http://127.0.0.1:5000 et colle tes clés Agnes.'
Write-Host '  3. Si AGH est en ligne, configure le compte OpenAI-compatible sur http://127.0.0.1:4180/.'
if (-not $NoPause) { Read-Host 'Appuie sur Entrée pour fermer' }
