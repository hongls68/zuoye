# zuoye — AI 交互课 作业仓库

**ESP32-S3-EYE 开发板 → Wi-Fi 上传 → 自建服务器 → 网页展示 + 视觉推理 + 多源交互**

一套最小但完整的物联网/交互链路：板载 **QMA7981 三轴加速度计**与 **OV2640 摄像头**采集真实数据，
经 Wi-Fi 上传到自建服务器（跑在本机，非 VPS），服务端落库、判定画面可用性、接本机视觉模型推理，
浏览器展示实时数据、指令时间线、多源状态与交互上下文。

> **部署 / 排错 / 接口清单 / 验收步骤**：[`ai_week/README.md`](ai_week/README.md)
> **1—12 周总账**：[`ai_week/第十二周-用户纠错影响后续提醒.md` 第七节](ai_week/第十二周-用户纠错影响后续提醒.md#七第-1--12-周总体对账截至本轮)

---

## 一、仓库结构

```
zuoye/
├── README.md                          ← 本文件（导航 + 审阅入口）
└── ai_week/                           ← 全部作业平铺在此，不按周分子目录
    ├── README.md                      ← 部署入口 / 接口清单 / 排错（先看这个）
    ├── start-server.bat               ← 一键启动服务端并打开网页
    ├── server/
    │   ├── server.py                  ← HTTP 路由 / 存储 / 查询（标准库）
    │   ├── index.html                 ← 网页（数据 / 画廊 / 四块新面板）
    │   ├── interaction.py             ← 第7/10/11/12周：画面可用性、四态、上下文、提醒偏好
    │   ├── vision.py                  ← 第8周：真实 Ollama vision 推理 + 结构化结果 + 纠正
    │   ├── askprompt.py               ← 第9周：视觉事件触发主动询问 / 冷却 / 反馈优先级
    │   ├── nl_agent.py                ← 第4周：受限工具 + 出口守卫
    │   ├── voice.py                   ← 第5/6周：ASR/TTS + 会话状态机 + 迟到隔离
    │   ├── selftest_*.py              ← 11 个自测（含隔离实例，互不干扰）
    │   ├── trace_closed_loop.py       ← 单次「请求—回执—新观测」追踪（只读）
    │   └── data.db / snapshots/       ← 运行时生成，已 gitignore
    ├── firmware/                      ← ESP-IDF v5.5.5 固件工程
    │   └── main/
    │       ├── app_config.example.h   ← 入库模板（不含凭据）
    │       ├── app_config.h           ← ⚠️ 本地填写，含密码，已 gitignore
    │       ├── main.c                 ← 主循环：采集 → 上传 → 断网缓存补传
    │       ├── qma7981.c/.h           ← 加速度计驱动（I2C 互斥锁）
    │       └── camera.c/.h            ← OV2640（SCCB 复用 I2C_NUM_0）
    ├── hardware/                      ← 外壳结构 SVG（有渲染结果，改完须看渲染）
    ├── tools/render_svg.py            ← SVG 渲染验收 / 越界检查
    ├── 12 份周文档 + 复盘 / 状态机 / 协作记录 / 断网补传设计说明
    └── archive/                       ← 迭代过程留档
```

---

## 二、内容索引

| 文件 | 内容 | 周次 |
|---|---|---|
| [`ai_week/README.md`](ai_week/README.md) | 部署、运行、接口清单、排错 | 1—14 |
| [`ai_week/状态机与数据契约.md`](ai_week/状态机与数据契约.md) | 各状态定义与字段含义（按当前代码写） | 1—5 |
| [`ai_week/项目复盘与踩坑记录.md`](ai_week/项目复盘与踩坑记录.md) | 踩坑 + 分层排错方法论 + 22 节复盘 | 1—14 |
| [`ai_week/AI协作记录与提示词归档.md`](ai_week/AI协作记录与提示词归档.md) | 提示词案例与协作过程 | 1—12 |
| [`ai_week/第一周-传感采集与Web展示.md`](ai_week/第一周-传感采集与Web展示.md) | 采集—存储—展示链路 | 1 |
| [`ai_week/第二周作业-项目计划与四课实施方案（版本迭代稿）.md`](ai_week/第二周作业-项目计划与四课实施方案（版本迭代稿）.md) | 计划书 v1.0 + 实施方案 v1.1 | 2 |
| [`ai_week/断网补传设计说明.md`](ai_week/断网补传设计说明.md) | SPIFFS 队列 / FIFO / 先传后删 | 2 |
| [`ai_week/第三周-按键触发与物理反馈闭环.md`](ai_week/第三周-按键触发与物理反馈闭环.md) | 按键求助 + 三层状态 + 走查 | 3 |
| [`ai_week/第四周-用自然语言查询与请求采集.md`](ai_week/第四周-用自然语言查询与请求采集.md) | 受限工具 + 出口守卫 | 4 |
| [`ai_week/第五周-传感器示波器与姿态孪生.md`](ai_week/第五周-传感器示波器与姿态孪生.md) | 20Hz 波形 + 姿态；附录 A 为课程第 5 周语音播报闭环 | 5 |
| [`ai_week/第六周-语音任务的澄清与停止.md`](ai_week/第六周-语音任务的澄清与停止.md) | 语音澄清/停止/迟到隔离（版本号 + 真实验证） | 6 |
| [`ai_week/第七周-按需环境图像.md`](ai_week/第七周-按需环境图像.md) | 按需拍照 + 画面可用性判定 | 7 |
| [`ai_week/第八周-把视觉推理结果变成可理解反馈.md`](ai_week/第八周-把视觉推理结果变成可理解反馈.md) | 真实 Ollama vision + 结构化结果 + 人工纠正 | 8 |
| [`ai_week/第九周-视觉事件触发主动询问.md`](ai_week/第九周-视觉事件触发主动询问.md) | 事件触发 + 确认/忽略 + 冷却 | 9 |
| [`ai_week/第十周-区分传感器观测与当前状态.md`](ai_week/第十周-区分传感器观测与当前状态.md) | 四态 + 服务钟数据年龄；无定位硬件如实标 | 10 |
| [`ai_week/第十一周-多源证据上下文.md`](ai_week/第十一周-多源证据上下文.md) | 三层分离 + 追问 + 规则版本 | 11 |
| [`ai_week/第十二周-用户纠错影响后续提醒.md`](ai_week/第十二周-用户纠错影响后续提醒.md) | 去重 / 冷却 / 偏好 / 回退 + 1—12 周总账 | 12 |
| [`ai_week/第十三周-连接目标端推理与联网服务.md`](ai_week/第十三周-连接目标端推理与联网服务.md) | 三层运行位置 / ONNX 目标端推理 / 本地降级 | 13 |
| [`ai_week/第十四周-断网时明确告知与恢复后补传.md`](ai_week/第十四周-断网时明确告知与恢复后补传.md) | 断网四态 / 待发送不可观测 / 补传时间 | 14 |
| [`ai_week/教师平台部署说明.md`](ai_week/教师平台部署说明.md) | 教师平台部署实测 / 子路径适配 / 平台侧降级 | — |
| [`ai_week/审阅视角自评报告.md`](ai_week/审阅视角自评报告.md) | 14周逐条对账 / 自扣分点 / 图片证据 | 1—14 |

**诚实的完成度**：第 **1—14 周**均有真实代码与自测（13 个 `selftest_*.py` 全绿）。
第 5 周文档主题是示波器（加做），课程要求的语音播报在第五周文档附录 A；
第 6 周的澄清/停止/迟到隔离已落地并端到端验证；第 13 周目标端 ONNX 真推理；
第 14 周断网四态接口。语音入口在浏览器 + 电脑麦克风（非板载麦克风，已如实标注）。

**真机证据（2026-12-04 补齐）**：按键四段闭环全通（本地确认 → VPS 接收 → 查看者回应 → 回空闲），
串口逐行证据见第三周 §11；过程里抓出并修掉两个静默 bug（复盘 §22）。
板子目前离线，平台库里是历史数据 —— 页面会如实标 STALE，不冒充在线。

**仍未做**（如实标，不假装）：同伴走查（要真人）、第 8 周高分误判课堂样本、
GNSS 硬件缺席用同构替代、板载麦克风/LCD/蜂鸣未接。逐条见 `审阅视角自评报告.md`。

---

## 三、最快验收（给审阅者）

```bash
cd D:/zuoye
git log --oneline -8                     # 看真实提交序列（不写死笔数）
git status --short                       # 应为空

cd ai_week/server
python -m pip install Pillow             # 画面可用性判定需要
python server.py                         # 起服务，浏览器打开 http://127.0.0.1:8000/
```

自测（11 个，全部应通过）：

```bash
cd ai_week/server
for t in selftest_*.py; do python "$t"; done     # selftest_command.py 需先起服务
python selftest_vision.py --real                  # 可选：真跑 Ollama vision（需模型带 vision 能力）
python selftest_voice.py --real                   # 可选：真跑 faster-whisper ASR + pyttsx3 TTS
python selftest_page.js                           # 页面渲染守卫（需 node + agent-browser 环境）
```

关键接口（无需板子）：

```bash
curl --noproxy '*' http://127.0.0.1:8000/api/health
curl --noproxy '*' 'http://127.0.0.1:8000/api/source-states?device_id=s3eye-group01'
curl --noproxy '*' -X POST -H 'Content-Type: application/json' \
     -d '{"device_id":"s3eye-group01"}' http://127.0.0.1:8000/api/context
```

**没有板子时的预期表现（别误判成功能坏了）**：

- `/api/source-states` 会如实显示 `STALE` + 数据年龄（板子离线时这是**正确行为**，
  不是 bug）；无定位硬件显示 `NOT_AVAILABLE`，不补假坐标。
- 所有 10 个 `selftest_*.py` 都不依赖真板子（各自起隔离实例或用 API）：
  包括指令闭环、三层状态、视觉推理、多源状态、语音 ASR/TTS、迟到结果隔离。
  **自测全绿 = 服务端逻辑正确**，真机证据另见复盘 §19/§20。
- 第 3 周**物理按键 → GPIO0** 已在真机走通四段（本地确认 → VPS 接收 → 查看者回应 → 回空闲），
  证据见第三周文档 §11 与复盘 §22；那之前卡在两个"服务端收下了、板子却说没成"的静默 bug，
  修法也在 §22。板子离线时页面会显示 STALE，属正确行为。
- 仍待真人完成：第 3 周的**同伴操作走查**（脚本 `walkthrough_help.py` 刻意不代填）。

---

## 四、硬件与链路

| 项目 | 值 | 说明 |
|---|---|---|
| 开发板 | ESP32-S3-EYE | N8R8，8MB Octal PSRAM |
| 加速度计 | QMA7981 三轴 | ±8g，1024 LSB/g（原厂手册 Rev.A p20） |
| 摄像头 | OV2640 | SCCB 复用加速度计的 I2C_NUM_0（GPIO4/5） |
| 串口 | COM4 | 原生 USB Serial/JTAG |
| 供电 | 充电宝 USB-C 5V ≥500mA | 可脱机运行 |
| 网络 | 2.4 GHz Wi-Fi（只能连 "431"） | 板子不支持 5 GHz |

```
[板子] QMA7981 1Hz/20Hz 波形 · OV2640 按需/周期帧 · BOOT 按键 · SPIFFS 断网补传
          │ Wi-Fi 2.4G
          ▼
[服务端 :8000] 采集入库 · 指令时间线(全服务钟) · 画面可用性/遮挡判定 · Ollama vision 推理
               · 四源状态+数据年龄 · 三层上下文 · 主动询问 · 提醒去重/冷却/偏好回退
          ▼
[网页] 实时数值 · 画廊(可用性章+推理按钮) · 指令时间线 · 多源状态 · 上下文 · 询问 · 偏好
```

---

## 五、关键提交

完整历史用 `git log --oneline` 现查。几个节点：

| 提交 | 说明 |
|---|---|
| `fc48008` | 初始：加速度计采集 + Wi-Fi 上传 |
| `5b2738d` | 新增 OV2640 摄像头 + 无线传图 |
| `22e0566` | 补做断网补传（计划书标为"不是可选项"的那条） |
| `35ff65a` | 第 5 周：20Hz 波形 + 姿态孪生 |
| `9d5938e` | 波形/姿态接入自然语言问答 |
| `ed5d49e` | 真机跑通第 2 周闭环，修三个"不报错但功能坏"的缺陷 |
| `58a6abf` | 第 6—12 周逐条对账文档 |
| `5874b5d` | 第 7—12 周功能落地（视觉 / 多源 / 上下文 / 提醒） |

摄像头全部包在 `CAMERA_ENABLE` 宏与独立 `camera.c` 里，设为 0 重新编译即退化为纯加速度版本。

---

## 六、说明

- **本仓库是公开（public）仓库。**
  `firmware/main/app_config.h` 曾从第一个提交起就带真实 Wi-Fi 密码（2026-10-08 发现）。
  现已 `git rm --cached` 并加入 `.gitignore`，模板只有 `app_config.example.h`。
  **但历史提交里仍有凭据，`.gitignore` 对已公开历史无效 —— 唯一有效补救是改 Wi-Fi 密码。**
  复用代码时请先改密码，再从模板复制配置。
- HTTP 与数据库部分只用 Python 标准库；**画面可用性判定需 Pillow**，视觉推理需本机 Ollama 且模型带 `vision` 能力
  （本机实测 `smtek/Qwen3.8-27B:Q2_K_XL-12gb` 配 `num_ctx=2048, num_gpu=20` 可加载）。
- `firmware/build/`、`managed_components/`、`server/data.db`、`server/snapshots/`、`*.log` 均已忽略。
- 1.5 GB 的 ESP-IDF 离线安装包不入库（超 GitHub 单文件 100 MB 上限），在仓库外 `D:\offline-installers\`。
- 目录结构调整后 CMake 缓存因绝对路径失效，编译前先 `idf.py fullclean`。
