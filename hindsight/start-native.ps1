#requires -Version 5.1

$ErrorActionPreference = 'Stop'

# Hindsight 从工作目录查找 .env；其中两个模型路径也相对于此目录。
Push-Location -LiteralPath $PSScriptRoot
try {
    if (-not (Test-Path -LiteralPath '.env' -PathType Leaf)) {
        throw '缺少 hindsight/.env，请先复制同目录的 .env.example 并填写密钥。'
    }
    python .\prepare_models.py .\model\hindsight-models
    if ($LASTEXITCODE -ne 0) {
        throw '模型准备失败，请查看上方错误并重新运行。'
    }

    hindsight-api --host 127.0.0.1 --port 8888
    exit $LASTEXITCODE
}
finally {
    Pop-Location
}
