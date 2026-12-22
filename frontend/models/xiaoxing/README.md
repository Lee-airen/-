# 小星 Live2D 模型目录

把 Cubism 导出的模型文件放进本目录，前端会**自动**从立绘模式切换为真 Live2D 模式，无需改代码：

```
frontend/models/xiaoxing/
├── xiaoxing.moc3
├── xiaoxing.model3.json      ← 名字要和 avatar-config.json 的 modelFile 一致
├── xiaoxing.physics3.json    ← 可选：头发/外袍物理摆动
├── xiaoxing.cdi3.json        ← 可选：参数中文名
└── textures/
    └── xiaoxing_0.png        ← 分层贴图（正常 2048 或 4096 方图）
```

## 运行时库（已内置在 renderer/vendor/）

```
frontend/renderer/vendor/pixi.min.js                       ← pixi.js v7（已内置）
frontend/renderer/vendor/live2dcubismcore.min.js           ← 官方 Cubism 4 Core（2026-12-22 已内置）
frontend/renderer/vendor/pixi-live2d-display/cubism4.min.js
```

加载顺序固定为 **pixi → Cubism Core → cubism4**（Core 必须先于 cubism4 加载）。

**按需加载**：启动时先 `GET` 探测本目录的 `xiaoxing.model3.json`，不存在就直接使用立绘模式（情绪表情贴图），不会再加载上面这些脚本；放入模型文件并重启后会自动切换为真 Live2D。若加载了 pixi 但 Core 缺失/加载失败，也会安全回退立绘模式。

## 必备参数 ID（模型里必须有，否则对应动效不生效）

| 参数 | 作用 |
|---|---|
| `ParamAngleX / Y / Z` | 头部旋转（鼠标跟随）|
| `ParamEyeBallX / Y` | 眼球视线 |
| `ParamEyeLOpen / ParamEyeROpen` | 眨眼（Cubism 自带自动眨眼）|
| `ParamMouthOpenY` | 口型开合（回复时驱动）|
| `ParamMouthForm` | 嘴型弧度 |
| `ParamBreath` | 呼吸 |

## 表情（expressions）建议清单

`neutral` / `smile` / `talk` / `surprise` / `sad` / `wink`
对应 `../renderer/assets/xiaoxing-expressions.png` 的 6 格，在 Cubism 里逐个做成 `.exp3.json` 并在 model3.json 的 `Expressions` 数组注册。
