"""
FastAPI 后端服务 - 对话、记忆、情绪与界面设置 API
"""

import os
import json
import socket
import anyio
from typing import Literal, Optional
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse
from pydantic import BaseModel, Field
from dotenv import load_dotenv

from chat_engine import ChatEngine, ChatModelError, DraftRejected, TurnUnavailable
from mobile_access import mobile_access_allowed
from proactive_service import ProactiveService

# 加载 .env 中的 API Key
load_dotenv()

app = FastAPI(title="AI Chatbot Backend", version="2.0.0")

# Electron 通过主进程 IPC 访问后端，渲染页面不直接跨域调用；
# 因此不开放通配 CORS，避免任意网页访问本机 API。
# 手机网页版与后端同源（都由本进程提供），同样不需要 CORS。

_MOBILE_PAGE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mobile.html")
_MOBILE_UNAUTHORIZED_HTML = (
    "<!doctype html><html lang='zh-CN'><meta charset='utf-8'>"
    "<meta name='viewport' content='width=device-width, initial-scale=1'>"
    "<body style='background:#0F131D;color:#F4F6FB;font-family:sans-serif;padding:32px 20px;'>"
    "<h2>需要访问口令</h2>"
    "<p style='color:#94A3B8;line-height:1.7'>这个页面只对设置了口令的手机开放。"
    "请在地址后面加上 <code>?token=口令</code> 再打开"
    "（口令是启动后端时设置的 XIAOXING_MOBILE_TOKEN）。</p></body></html>"
)


@app.middleware("http")
async def mobile_access_guard(request: Request, call_next):
    """手机/局域网访问控制：配置了口令后，非本机请求必须带口令；本机回环不受影响。"""
    client_host = request.client.host if request.client else ""
    supplied = request.headers.get("x-mobile-token") or request.query_params.get("token") or ""
    if not mobile_access_allowed(request.url.path, client_host, supplied):
        if request.url.path.startswith("/api/"):
            return JSONResponse({"detail": "需要访问口令"}, status_code=401)
        return HTMLResponse(_MOBILE_UNAUTHORIZED_HTML, status_code=401)
    return await call_next(request)


# 初始化对话引擎（含 Mem0 记忆系统）
# XIAOXING_DATA_DIR 可选：给手机测试单独指定数据目录，避免与桌面端真实数据混在一起。
API_KEY = os.getenv("DEEPSEEK_API_KEY", "")
if not API_KEY:
    print("[WARN] 未设置 DEEPSEEK_API_KEY，请在 .env 文件中配置")

_DATA_DIR = os.getenv("XIAOXING_DATA_DIR", "").strip() or None
engine = ChatEngine(api_key=API_KEY, data_dir=_DATA_DIR)
proactive_service = ProactiveService(engine, data_dir=_DATA_DIR)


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
    turn_id: Optional[str] = Field(None, min_length=1, max_length=100)
    retry: bool = False


class ChatResponse(BaseModel):
    reply: str
    user_id: str
    emotion: dict


class MemoryItem(BaseModel):
    id: str
    memory: str


class MemoryEdit(BaseModel, extra="forbid"):
    version: str = Field(min_length=1, max_length=64)
    value: str = Field(min_length=1, max_length=64)
    kind: Literal["corrected", "superseded"]


class SettingsUpdate(BaseModel):
    font_size: Optional[Literal["small", "medium", "large"]] = None
    reduced_motion: Optional[bool] = None
    show_message_avatars: Optional[bool] = None
    send_key: Optional[Literal["enter", "ctrl_enter"]] = None
    show_avatar_stage: Optional[bool] = None
    proactive_enabled: Optional[bool] = None


# ===== 手机网页版入口 =====

@app.get("/")
def root_redirect():
    """根路径直接跳到手机聊天页，方便手机只输入 IP:端口。"""
    return RedirectResponse(url="/m")


@app.get("/m")
def mobile_page():
    """手机浏览器聊天页（自包含 HTML，流式回复、历史回填、记忆面板）。"""
    try:
        with open(_MOBILE_PAGE_PATH, "r", encoding="utf-8") as f:
            return HTMLResponse(f.read())
    except OSError:
        raise HTTPException(status_code=500, detail="移动端页面缺失")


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

    try:
        reply = engine.chat(request.user_id, request.message, turn_id=request.turn_id, retry=request.retry)
    except TurnUnavailable as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ChatModelError as exc:
        message = str(exc) if isinstance(exc, DraftRejected) else "模型暂时没有响应"
        return JSONResponse({"error": message, "code": exc.code}, status_code=502)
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
            turn_id=body.turn_id, retry=body.retry,
        )
        try:
            for token in gen:
                # 每个 token 前检查客户端是否已断开
                if _is_disconnected(req):
                    break
                yield f"data: {json.dumps({'token': token}, ensure_ascii=False)}\n\n"
        except TurnUnavailable as exc:
            yield f"data: {json.dumps({'error': {'code': 'turn_unavailable', 'message': str(exc)}}, ensure_ascii=False)}\n\n"
            return
        except ChatModelError as exc:
            # 一句都没说出口就失败：发一条错误事件，前端给出友好的“重试”入口，
            # 不再把“我不太清楚”当成小星的话展示给用户。
            message = str(exc) if isinstance(exc, DraftRejected) else "模型暂时没有响应"
            yield f"data: {json.dumps({'error': {'code': exc.code, 'message': message}}, ensure_ascii=False)}\n\n"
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


@app.patch("/api/memories/{user_id}/{memory_id}")
def edit_memory(user_id: str, memory_id: str, body: MemoryEdit):
    result = engine.edit_memory(user_id, memory_id, body.version, body.value, body.kind)
    status = {"ok": 200, "conflict": 409, "invalid": 422}.get(result["status"], 500)
    return JSONResponse(content=result, status_code=status)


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


# ===== 主动消息 API =====

@app.get("/api/proactive/{user_id}")
def poll_proactive(user_id: str):
    """前端轮询入口：到点则生成一条主动消息并返回，否则 message 为 null。"""
    return proactive_service.poll(user_id)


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

def _detect_lan_ip() -> str:
    """尽量探测本机在局域网里的 IPv4 地址（UDP connect 不会真的发包）。"""
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.connect(("8.8.8.8", 80))
            return sock.getsockname()[0]
        finally:
            sock.close()
    except OSError:
        return ""


if __name__ == "__main__":
    import uvicorn
    host = os.getenv("XIAOXING_HOST", "127.0.0.1").strip() or "127.0.0.1"
    port = int(os.getenv("XIAOXING_PORT", "8000") or 8000)
    mobile_token = os.getenv("XIAOXING_MOBILE_TOKEN", "").strip()
    print("AI 聊天机器人后端启动中...", flush=True)
    print(f"API 地址: http://localhost:{port}", flush=True)
    print(f"API 文档: http://localhost:{port}/docs", flush=True)
    if host in ("0.0.0.0", "::"):
        lan_ip = _detect_lan_ip()
        token_hint = f"?token={mobile_token}" if mobile_token else ""
        if lan_ip:
            print(f"手机访问（同一 Wi-Fi）: http://{lan_ip}:{port}/m{token_hint}", flush=True)
        else:
            print(f"手机访问（同一 Wi-Fi）: http://<电脑局域网IP>:{port}/m{token_hint}", flush=True)
        if not mobile_token:
            print(
                "[WARN] 已开放局域网访问但未设置 XIAOXING_MOBILE_TOKEN：同一 Wi-Fi 下任何人都能访问，"
                "建议设置口令后再给手机用。",
                flush=True,
            )
    uvicorn.run(app, host=host, port=port)
