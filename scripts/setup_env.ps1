param(
    [switch]$AutoConfirm = $false,
    [string]$EnvRoot = ''
)

# 环境检查与安装脚本（setup_env.ps1）
# 用途：检查 Python 与依赖，缺失时安装到用户指定的环境目录（-EnvRoot 参数或交互输入）
# 安装前会请求用户确认（或通过 -AutoConfirm 跳过交互，确认动作由 skill 在对话中完成）；
# 依赖安装失败时自动回退国内镜像源。

$ErrorActionPreference = 'Stop'
if ($AutoConfirm -and -not $EnvRoot) {
    throw '自动确认模式必须通过 -EnvRoot 指定环境安装目录。'
}
if (-not $EnvRoot) {
    $EnvRoot = Read-Host '请输入环境安装目录的完整路径'
    $EnvRoot = $EnvRoot.Trim()
    if (-not $EnvRoot) {
        throw '未输入环境安装目录，无法继续。'
    }
}
$envRoot = $EnvRoot
$venvPython = Join-Path $envRoot 'venv\Scripts\python.exe'
$logDir = Join-Path (Get-Location) 'output\logs'
$logFile = Join-Path $logDir '环境日志.txt'
$deps = @('pymupdf', 'ebooklib', 'requests', 'fonttools', 'cu2qu', 'opencc-python-reimplemented')
$mirrors = @(
    'https://pypi.org/simple',
    'https://pypi.tuna.tsinghua.edu.cn/simple',
    'https://mirrors.aliyun.com/pypi/simple/'
)

function Write-Log($msg) {
    $line = "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') $msg"
    Write-Output $line
    Add-Content -LiteralPath $logFile -Value $line -Encoding UTF8
}

function Confirm-Yes($msg) {
    if ($AutoConfirm) {
        Write-Log "已自动确认：$msg"
        return $true
    }
    Write-Output $msg
    $ans = Read-Host
    return ($ans -eq 'y')
}

New-Item -ItemType Directory -Force -Path $logDir | Out-Null
Write-Log '环境检查开始。'

function Find-Python {
    foreach ($cand in @('python', 'py', 'python3')) {
        $cmd = Get-Command $cand -ErrorAction SilentlyContinue
        if ($cmd) {
            return $cand
        }
    }
    return $null
}

$pythonCmd = Find-Python
if ($pythonCmd) {
    Write-Log "找到 Python 命令：$pythonCmd"
}
if (-not $pythonCmd) {
    Write-Log '未找到 Python，需要先安装 Python。'
    if (Confirm-Yes '未找到 Python。是否使用 winget 安装 Python 3.12？') {
        winget install -e --id Python.Python.3.12 --accept-source-agreements --accept-package-agreements
        if ($LASTEXITCODE -ne 0) {
            Write-Log 'winget 安装 Python 失败。'
            throw 'winget 安装 Python 失败。'
        }
        $pythonCmd = Find-Python
        if (-not $pythonCmd) {
            throw 'winget 安装后仍未找到 Python，请手动安装后重试。'
        }
    }
    else {
        Write-Output '请手动安装 Python 3.12：打开 https://www.python.org/downloads/ ，安装时勾选“Add python.exe to PATH”，完成后重新运行本脚本。'
        Write-Log '用户选择手动安装，脚本结束。'
        exit 1
    }
}

Write-Output "检测到 Python 命令：$pythonCmd"
& $pythonCmd --version

if (-not (Test-Path -LiteralPath $envRoot)) {
    if (-not (Confirm-Yes "将创建环境目录：$envRoot。是否继续？")) {
        Write-Log '用户取消创建环境目录。'
        exit 1
    }
    New-Item -ItemType Directory -Force -Path $envRoot | Out-Null
    Write-Log "已创建环境目录：$envRoot"
}

if (-not (Test-Path -LiteralPath $venvPython)) {
    Write-Output "将创建虚拟环境：$envRoot\venv"
    & $pythonCmd -m venv (Join-Path $envRoot 'venv')
    if ($LASTEXITCODE -ne 0) {
        throw '创建虚拟环境失败。'
    }
    Write-Log '虚拟环境创建完成。'
}

& $venvPython -m pip --version *> $null
if ($LASTEXITCODE -ne 0) {
    Write-Log '虚拟环境缺少 pip，正在安装。'
    & $venvPython -m ensurepip --upgrade
    if ($LASTEXITCODE -ne 0) {
        throw 'pip 安装失败。'
    }
}

$installed = @()
foreach ($dep in $deps) {
    & $venvPython -m pip show $dep *> $null
    if ($LASTEXITCODE -eq 0) {
        $installed += $dep
    }
}
$need = @($deps | Where-Object { $_ -notin $installed })

if ($need.Count -gt 0) {
    if (-not (Confirm-Yes "需要安装依赖：$($need -join ', ')。是否开始安装？")) {
        Write-Log '用户取消安装依赖。'
        exit 1
    }
    foreach ($dep in $need) {
        $ok = $false
        foreach ($idx in $mirrors) {
            Write-Log "尝试从 $idx 安装 $dep ..."
            & $venvPython -m pip install --index-url $idx --disable-pip-version-check $dep
            if ($LASTEXITCODE -eq 0) {
                $ok = $true
                Write-Log "安装成功：$dep（源：$idx）"
                break
            }
            Write-Log "安装失败：$dep（源：$idx）"
        }
        if (-not $ok) {
            throw "依赖安装失败：$dep"
        }
    }
}
else {
    Write-Log '全部依赖已就绪。'
}

# OCR 识别环境（paddleocr API 客户端，独立虚拟环境，避免影响主环境依赖）
$ocrVenvPython = Join-Path $envRoot 'ocr-venv\Scripts\python.exe'
$ocrDeps = @('paddleocr', 'pymupdf')
if (-not (Test-Path -LiteralPath $ocrVenvPython)) {
    Write-Output "将创建 OCR 识别环境：$envRoot\ocr-venv"
    & $pythonCmd -m venv (Join-Path $envRoot 'ocr-venv')
    if ($LASTEXITCODE -ne 0) {
        throw '创建 OCR 识别环境失败。'
    }
    Write-Log 'OCR 识别环境创建完成。'
}

$ocrInstalled = @()
foreach ($dep in $ocrDeps) {
    & $ocrVenvPython -m pip show $dep *> $null
    if ($LASTEXITCODE -eq 0) {
        $ocrInstalled += $dep
    }
}
$ocrNeed = @($ocrDeps | Where-Object { $_ -notin $ocrInstalled })

if ($ocrNeed.Count -gt 0) {
    if (Confirm-Yes "需要安装 OCR 识别依赖：$($ocrNeed -join ', ')（官方 API 模式不安装飞桨引擎，体积约几百 MB）。是否开始安装？") {
        foreach ($dep in $ocrNeed) {
            $ok = $false
            foreach ($idx in $mirrors) {
                Write-Log "尝试从 $idx 安装 $dep（OCR 环境）..."
                & $ocrVenvPython -m pip install --index-url $idx --disable-pip-version-check $dep
                if ($LASTEXITCODE -eq 0) {
                    $ok = $true
                    Write-Log "OCR 安装成功：$dep（源：$idx）"
                    break
                }
                Write-Log "OCR 安装失败：$dep（源：$idx）"
            }
            if (-not $ok) {
                throw "OCR 依赖安装失败：$dep"
            }
        }
    }
    else {
        Write-Log '用户取消 OCR 依赖安装。'
        exit 1
    }
}
else {
    Write-Log 'OCR 识别依赖已就绪。'
}
New-Item -ItemType Directory -Force -Path (Join-Path $envRoot 'paddlex_cache') | Out-Null

# 字体下载（思源宋体 regular 与 heavy）
$fontDir = Join-Path $envRoot 'fonts'
$fontNames = @('SourceHanSerifSC-Regular.otf', 'SourceHanSerifSC-Heavy.otf')
$fontBases = @(
    'https://mirrors.tuna.tsinghua.edu.cn/adobe-fonts/source-han-serif/OTF/SimplifiedChinese',
    'https://mirrors.bfsu.edu.cn/adobe-fonts/source-han-serif/OTF/SimplifiedChinese'
)
New-Item -ItemType Directory -Force -Path $fontDir | Out-Null
$missingFonts = @($fontNames | Where-Object { -not (Test-Path -LiteralPath (Join-Path $fontDir $_)) })
if ($missingFonts.Count -gt 0) {
    if (Confirm-Yes ("需要下载字体：$($missingFonts -join ', ')。是否开始下载？")) {
        foreach ($f in $missingFonts) {
            $ok = $false
            foreach ($b in $fontBases) {
                try {
                    Invoke-WebRequest -Uri ($b + '/' + $f) -OutFile (Join-Path $fontDir $f) -TimeoutSec 300
                    Write-Log "字体下载成功：$f（源：$b）"
                    $ok = $true
                    break
                }
                catch {
                    Write-Log "字体下载失败：$f（源：$b）"
                }
            }
            if (-not $ok) {
                throw "字体下载失败：$f"
            }
        }
    }
    else {
        Write-Log '用户取消字体下载。'
        exit 1
    }
}
else {
    Write-Log '字体已就绪。'
}

Write-Output ''
Write-Output '环境检查完成。'
Write-Output "Python 环境：$venvPython"
Write-Output "OCR 识别环境：$ocrVenvPython"
Write-Output "字体目录：$fontDir"
Write-Output "日志文件：$logFile"
Write-Log '环境检查完成。'
