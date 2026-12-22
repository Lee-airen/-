"""
FastAPI 后端服务 - 对话、记忆、情绪与界面设置 API
"""

import os
import json
import anyio
from typing import Literal, Optional
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from dotenv import load_dotenv

from chat_engine import ChatEngine, ChatModelError

# 加载 .env 中的 API Key
load_dotenv()

app = FastAPI(title="AI Chatbot Backend", version="2.0.0")

# Electron 通过主进程 IPC 访问后端，渲染页面不直接跨域调用；
# 因此不开放通配 CORS，避免任意网页访问本机 API。

# 初始化对话引擎（含 Mem0 记忆系统）
API_KEY = os.getenv("DEEPSEEK_API_KEY", "")
if not API_KEY:
    print("[WARN] 未设置 DEEPSEEK_API_KEY，请在 .env 文件中配置")

engine = ChatEngine(api_key=API_KEY)


# ===== 工具 =====

def _is_disconnected(req: Request) -> bool:
    """
    在 StreamingResponse 的同步生成器里检查客户端是否已断开。

    生成器由 Starlette 放进 anyio 线程池执行，事件循环仍在原线程，
    因此需要 anyio.from_thread 把协程桥回事件循环去问一次。
    桥接失败时返回 False —— 退化为"后端跑完、前端不再显示"，不影响正确性。
    """
    try:
        return bool(anyio.from_thread.run(req.is_disconnected))
    except Exception:
        return False


# ===== API 数据模型 =====

class ChatRequest(BaseModel):
    user_id: str = "default"
    message: str


class ChatResponse(BaseModel):
    reply: str
    user_id: str
    emotion: dict


class MemoryItem(BaseModel):
    id: str
    memory: str


class SettingsUpdate(BaseModel):
    font_size: Optional[Literal["small", "medium", "large"]] = None
    reduced_motion: Optional[bool] = None
    show_message_avatars: Optional[bool] = None
    send_key: Optional[Literal["enter", "ctrl_enter"]] = None
    show_avatar_stage: Optional[bool] = None


# ===== 对话 API =====

@app.get("/api/health")
def health_check():
    """健康检查"""
    memory_details = engine.memory_details()
    return {
        "status": "ok",
        "api_key_set": bool(API_KEY),
        "memory_available": engine.memory_available(),
        "memory_mode": engine.memory_mode(),
        "mem0_requested": memory_details["mem0_requested"],
        "mem0_error": memory_details["mem0_error"],
    }


@app.post("/api/chat", response_model=ChatResponse)
def chat(request: ChatRequest):
    """发送消息并获取回复"""
    if not API_KEY:
        raise HTTPException(
            status_code=500,
            detail="未配置 DEEPSEEK_API_KEY，请在 .env 文件中设置"
        )

    reply = engine.chat(request.user_id, request.message)
    return ChatResponse(
        reply=reply,
        user_id=request.user_id,
        emotion=engine.get_emotion(request.user_id),
    )


@app.post("/api/chat/stream")
async def chat_stream(req: Request, body: ChatRequest):
    """流式对话接口 - SSE；客户端断开（点了「停止」）即终止生成"""
    if not API_KEY:
        raise HTTPException(status_code=500, detail="未配置 DEEPSEEK_API_KEY")

    def event_generator():
        gen = engine.chat_stream(
            body.user_id,
            body.message,
            should_stop=lambda: _is_disconnected(req),
        )
        try:
            for token in gen:
                # 每个 token 前检查客户端是否已断开
                if _is_disconnected(req):
                    break
                yield f"data: {json.dumps({'token': token}, ensure_ascii=False)}\n\n"
        except ChatModelError:
            # 一句都没说出口就失败：发一条错误事件，前端给出友好的“重试”入口，
            # 不再把“我不太清楚”当成小星的话展示给用户。
            yield f"data: {json.dumps({'error': {'code': 'model_unavailable', 'message': '模型暂时没有响应'}}, ensure_ascii=False)}\n\n"
            return
        finally:
            # 中断时关闭生成器，触发 chat_engine 的 finally 把已输出的内容落盘
            gen.close()
        # 流式结束后读取当前情绪状态，避免提前缓存导致清空后的旧心情回写。
        emotion = engine.get_emotion(body.user_id)
        yield f"data: {json.dumps({'done': True, 'meta': emotion}, ensure_ascii=False)}\n\n"

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream"
    )


@app.get("/api/greeting/{user_id}")
def get_greeting(user_id: str = "default"):
    """获取开场白"""
    greeting = engine.get_greeting(user_id)
    return {"greeting": greeting, "user_id": user_id}


@app.get("/api/history/{user_id}")
def get_history(user_id: str, limit: int = 40):
    """取最近的短期对话历史，供前端重启后回填聊天界面"""
    messages = engine._get_history(user_id)
    window = messages[-limit:] if limit > 0 else messages
    return {"messages": window, "count": len(window), "total": len(messages)}


@app.post("/api/history/clear/{user_id}")
def clear_history(user_id: str):
    """清空对话历史、摘要、心情和边界冷却；保留固定人设与长期记忆。"""
    engine.clear_history(user_id)
    return {
        "status": "ok",
        "persona": "preserved",
        "relationship": "preserved",
        "cooldown": "reset",
        "message": "对话历史已清空，小星的固定人设与关系进展保留",
    }


# ===== 记忆管理 API =====

@app.get("/api/memories/{user_id}")
def get_memories(user_id: str):
    """获取用户的所有长期记忆"""
    memories = engine.get_memories(user_id)
    memory_details = engine.memory_details()
    return {
        "memories": memories,
        "count": len(memories),
        "memory_enabled": engine.memory_available(),
        "memory_mode": engine.memory_mode(),
        "mem0_requested": memory_details["mem0_requested"],
        "mem0_error": memory_details["mem0_error"],
    }


@app.delete("/api/memories/{user_id}/{memory_id}")
def delete_memory(user_id: str, memory_id: str):
    """删除指定记忆"""
    result = engine.delete_memory(user_id, memory_id)
    return result


@app.delete("/api/memories/{user_id}")
def clear_memories(user_id: str):
    """清空对话历史与长期记忆；固定人设与关系进展保留，只重置临时心情和边界冷却。"""
    result = engine.clear_memories(user_id)
    return result

# ===== 关系进展 API =====

@app.get("/api/relationship/{user_id}")
def get_relationship(user_id: str):
    """读取关系进展摘要；默认尚未表白，不返回本机证据原文。"""
    return {"user_id": user_id, "relationship": engine.get_relationship(user_id)}


@app.post("/api/relationship/reset/{user_id}")
def reset_relationship(user_id: str):
    """仅重置关系进展；不清空历史、摘要、长期记忆或固定人设。"""
    return {"user_id": user_id, "relationship": engine.reset_relationship(user_id)}


# ===== 情绪系统 API =====

@app.get("/api/emotion/{user_id}")
def get_emotion(user_id: str):
    """读取小星当前心情与最近一轮用户情绪参考"""
    return engine.get_emotion(user_id)


# ===== 界面设置 API =====

@app.get("/api/settings/{user_id}")
def get_settings(user_id: str):
    """获取用户界面设置"""
    return {"user_id": user_id, "settings": engine.get_settings(user_id)}


@app.patch("/api/settings/{user_id}")
def update_settings(user_id: str, request: SettingsUpdate):
    """局部更新用户界面设置"""
    patch = request.model_dump(exclude_unset=True, exclude_none=True)
    try:
        settings = engine.update_settings(user_id, patch)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    return {"user_id": user_id, "settings": settings}


# ===== 启动 =====
if __name__ == "__main__":
    import uvicorn
    print("AI 聊天机器人后端启动中...", flush=True)
    print("API 地址: http://localhost:8000", flush=True)
    print("API 文档: http://localhost:8000/docs", flush=True)
    uvicorn.run(app, host="127.0.0.1", port=8000)
