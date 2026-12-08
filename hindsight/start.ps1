#requires -Version 5.1

$ErrorActionPreference = 'Stop'

# 配置相对于脚本定位，从项目根目录或其他目录运行都会使用同一份配置。
$containerName = 'ameng-hindsight-demo'
$envFile = Join-Path $PSScriptRoot '.env'
$imageName = 'ghcr.io/vectorize-io/hindsight:latest'
$modelDir = Join-Path $PSScriptRoot 'model\hindsight-models'
$prepareScript = Join-Path $PSScriptRoot 'prepare_models.py'

# 先确认 Docker 查询成功，避免把引擎未启动或权限错误误当成容器不存在。
$containerState = docker container ls --all `
    --filter ('name=^/' + $containerName + '$') `
    --format '{{.State}}'

if ($LASTEXITCODE -ne 0) {
    throw '无法查询 Docker 容器，请确认 Docker Desktop 已启动且当前终端可以访问 Docker。'
}

# 模型挂载在创建容器时固定。避免从旧容器或另一个项目副本的目录读取权重。
if ($containerState) {
    $labelsJson = docker container inspect --format '{{json .Config.Labels}}' $containerName
    if ($LASTEXITCODE -ne 0) {
        throw '读取容器配置失败，请查看 Docker 错误信息。'
    }
    if (($labelsJson | ConvertFrom-Json).'ameng.hindsight.models' -ne $modelDir) {
        throw "现有容器未绑定本项目的模型目录。请按 hindsight/README.md 的重建步骤保留原数据卷并重新创建 $containerName。"
    }
}
if ($containerState -eq 'running') {
    Write-Host "容器 $containerName 已在运行。"
}
else {
    if (-not $containerState -and -not (Test-Path -LiteralPath $envFile -PathType Leaf)) {
        throw "缺少配置文件 $envFile，请先复制同目录的 .env.example 为 .env 并填写密钥。"
    }

    # 准备阶段用镜像自带的 Python，可写模型目录。无需宿主机 Python 或数据库凭证。
    [IO.Directory]::CreateDirectory($modelDir) | Out-Null
    docker run --rm `
        --mount "type=bind,source=$modelDir,target=/models" `
        --mount "type=bind,source=$prepareScript,target=/prepare_models.py,readonly" `
        --env HF_ENDPOINT --env HF_HUB_DISABLE_XET --env HF_HUB_OFFLINE `
        --entrypoint /app/api/.venv/bin/python $imageName /prepare_models.py /models
    if ($LASTEXITCODE -ne 0) {
        throw '模型准备失败，请查看上方错误并重新运行。'
    }
    if ($containerState) {
        docker start $containerName
    }
    else {
        # 服务只读模型；数据库仍使用原命名卷。Linux 模型路径覆盖环境文件中的 Windows 路径。
        docker run -d `
            --name $containerName `
            --label "ameng.hindsight.models=$modelDir" `
            --shm-size=1g --stop-timeout 75 `
            -p 127.0.0.1:8888:8888 -p 127.0.0.1:9999:9999 `
            --env-file $envFile `
            -e HINDSIGHT_API_EMBEDDINGS_LOCAL_MODEL=/models/embeddings `
            -e HINDSIGHT_API_RERANKER_LOCAL_MODEL=/models/reranker `
            --mount "type=bind,source=$modelDir,target=/models,readonly" `
            -v ameng-hindsight-demo-data:/home/hindsight/.pg0 `
            $imageName
    }
    if ($LASTEXITCODE -ne 0) {
        throw '启动 Hindsight 容器失败，请检查上方 Docker 错误信息。'
    }
}

# Docker 返回成功只表示容器进程已启动，模型和数据库仍可能正在初始化。
Write-Host '初始化完成后访问：'
Write-Host '  管理界面：http://localhost:9999'
Write-Host '  API：http://localhost:8888'
Write-Host "查看日志：docker logs --tail 100 -f $containerName"
Write-Host "健康检查：Invoke-RestMethod 'http://localhost:8888/health'"
