#requires -Version 5.1

$ErrorActionPreference = 'Stop'

# 配置相对于脚本定位，从项目根目录或其他目录运行都会使用同一份配置。
$containerName = 'ameng-hindsight-demo'
$envFile = Join-Path $PSScriptRoot '.env'

# 先确认 Docker 查询成功，避免把引擎未启动或权限错误误当成容器不存在。
$containerState = docker container ls --all `
    --filter ('name=^/' + $containerName + '$') `
    --format '{{.State}}'

if ($LASTEXITCODE -ne 0) {
    throw '无法查询 Docker 容器，请确认 Docker Desktop 已启动且当前终端可以访问 Docker。'
}

if ($containerState -eq 'running') {
    Write-Host "容器 $containerName 已在运行。"
    Write-Host '继续使用容器创建时的配置；本目录 .env 的修改不会自动应用。'
}
elseif ($containerState) {
    # 已存在的容器直接启动，保留其数据、模型缓存和创建时的环境变量。
    docker start $containerName
    if ($LASTEXITCODE -ne 0) {
        throw '启动现有容器失败，请检查上方 Docker 错误信息。'
    }
    Write-Host '已启动现有容器，使用创建时的配置；本目录 .env 的修改不会自动应用。'
}
else {
    if (-not (Test-Path -LiteralPath $envFile -PathType Leaf)) {
        throw "缺少配置文件 $envFile，请先复制同目录的 .env.example 为 .env 并填写密钥。"
    }

    # 沿用现有数据库卷和端口。固定卷名使容器重建后仍读取原有记忆数据。
    # 只绑定本机地址，模型缓存沿用镜像与容器自身的存储方式。
    docker run -d `
        --name $containerName `
        --shm-size=1g `
        --stop-timeout 75 `
        -p 127.0.0.1:8888:8888 `
        -p 127.0.0.1:9999:9999 `
        --env-file $envFile `
        -v ameng-hindsight-demo-data:/home/hindsight/.pg0 `
        ghcr.io/vectorize-io/hindsight:latest

    if ($LASTEXITCODE -ne 0) {
        throw '创建容器失败，请检查上方 Docker 错误信息。'
    }
    Write-Host '已创建并启动容器，配置来自本目录的 .env。'
}

# Docker 返回成功只表示容器进程已启动，模型和数据库仍可能正在初始化。
Write-Host '初始化完成后访问：'
Write-Host '  管理界面：http://localhost:9999'
Write-Host '  API：http://localhost:8888'
Write-Host "查看日志：docker logs --tail 100 -f $containerName"
Write-Host "健康检查：Invoke-RestMethod 'http://localhost:8888/health'"
