#!/bin/bash
# 一键启动后端服务
echo "🤖 正在启动 AI 聊天机器人后端..."

cd "$(dirname "$0")/backend"

# 检查 Python 环境
if command -v python3 &> /dev/null; then
    PYTHON=python3
elif command -v python &> /dev/null; then
    PYTHON=python
else
    echo "❌ 未找到 Python，请先安装 Python 3.8+"
    exit 1
fi

# 检查 .env 文件
if [ ! -f .env ]; then
    echo "⚠️  未找到 .env 文件，正在从模板创建..."
    cp .env.example .env
    echo "📝 请编辑 backend/.env，填入你的 DEEPSEEK_API_KEY"
    echo "   获取地址: https://platform.deepseek.com/"
    exit 1
fi

# 安装依赖（首次运行）
if [ ! -d "venv" ]; then
    echo "📦 首次运行，创建虚拟环境并安装依赖..."
    $PYTHON -m venv venv
    source venv/bin/activate
    pip install -r requirements.txt
else
    source venv/bin/activate
fi

echo "✅ 后端启动中 → http://localhost:8000"
$PYTHON main.py