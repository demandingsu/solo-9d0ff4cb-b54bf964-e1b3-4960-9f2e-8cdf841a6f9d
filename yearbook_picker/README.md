# 社团年册选片器（Yearbook Picker）

从若干张合照中选出一组裁切框，使**名单上每个人恰好露面一次**：每张原图最多选用
一个裁切框，截断人脸的候选框自动淘汰；提供网页标注、组合预览和 ZIP 打包下载。

## 功能与需求对照

| 需求 | 实现 |
| --- | --- |
| Flask + Pillow 网页 | `app/app.py`（Flask 路由）+ `app/imaging.py`（Pillow 裁图/打包/合成样例） |
| 录入名单 | 文本框每行一人，自动去空白、去重；`POST /api/roster` |
| 上传最多 12 张 PNG | 服务端校验数量、扩展名与真实 PNG 格式（`PIL.Image` 解析） |
| 按原图像素填写带姓名的人脸框 | 画布拖拽画框 + 表格直接改坐标，坐标全部为原图像素整数；支持增删改 |
| 每图至多 3 个候选裁切框 | 前后端双重限制（`MAX_CROPS_PER_IMAGE = 3`） |
| 淘汰截断人脸的框 | 候选框与任何人脸框相交时必须完整包含它，否则标记 `invalid` 并给出原因；越界/零面积/不含人脸同样淘汰 |
| 每张原图至多用一框 + 满足名单 | 回溯式精确覆盖（exact cover）求解，MRV 剪枝；约束在求解器中强制 |
| 预览入选裁图和姓名 | 方案面板按名单顺序展示裁图缩略图、姓名、来源照片与框坐标 |
| 打包下载同一组裁图 | ZIP 内含每个裁图 PNG（按姓名命名）+ `manifest.txt`（来源照片、姓名、像素框） |
| 素材/框/名单一改，旧下载失效 | 状态令牌 = 全量状态规范化 JSON 的 SHA-256；任何写操作都轮换令牌并删除旧 ZIP；旧预览/下载 URL 返回 `410 Gone` |
| 无解时停用下载并提示 | 下载按钮置灰，接口返回 `409`；页面与 API 给出具体诊断（谁无法覆盖 / 同图互斥 / 无有效框） |
| Docker Compose 启动 | 见下文，单容器 + 命名卷持久化 |
| 附一组合成样例 | 页面「载入合成样例」或 `python -m app.cli make-sample`；3 张合照、6 人名单、含 2 个故意截断的框 |

## 目录结构

```
yearbook_picker/
├── app/
│   ├── __init__.py
│   ├── app.py            # Flask 路由与 API
│   ├── solver.py         # 几何校验、截断淘汰、精确覆盖求解（纯函数，无 IO）
│   ├── storage.py        # JSON 状态、图片文件、令牌与下载失效
│   ├── imaging.py        # Pillow 裁图、ZIP 打包、合成样例
│   ├── cli.py            # make-sample / serve 命令行入口
│   ├── templates/index.html
│   └── static/{app.js,style.css}
├── tests/
│   ├── test_solver.py    # 17 个领域逻辑用例
│   └── test_app.py       # 8 个 HTTP 端到端用例（含上传/CRUD/失效/下载/上限）
├── sample/               # 样例说明（样例数据由 CLI 或页面按钮生成）
├── Dockerfile
├── docker-compose.yml
├── requirements.txt
└── README.md
```

## 运行方式

### Docker Compose（推荐）

```bash
cd yearbook_picker
docker compose up --build
# 浏览器打开 http://localhost:8000
```

数据保存在命名卷 `yearbook-data`（容器内 `/data`），重启不丢；容器以单 worker
gunicorn 运行（状态与锁在进程内，多 worker 需要外部存储，属已知边界）。

### 本地直接运行

```bash
pip install -r requirements.txt
python -m app.cli serve --port 8000          # 或 flask --app app.app run
# 生成样例数据到指定目录：
python -m app.cli make-sample ./instance
YEARBOOK_DATA_DIR=./instance python -m app.cli serve
```

打开页面后：

1. 在「名单」中每行一个姓名并保存；
2. 上传 PNG（或直接点「载入合成样例」）；
3. 选择「画人脸框」模式，填姓名后在图上拖拽，或在右侧表格录入像素坐标；
4. 切到「画候选裁切框」模式，每张图最多画 3 个；截断/越界的框会显示红色「淘汰」；
5. 底部查看组合结果；有解时可预览并点「打包下载」，无解时按钮停用并显示原因。

## 求解模型

- 每个候选框经过校验后得到它**完整包含**的人脸姓名集合；
- 只保留名单内的姓名用于覆盖，非名单成员标记为「额外人脸」但不影响可行性；
- 一个框内同一名单姓名出现两次时该框淘汰（无法唯一覆盖）；
- 求解 = 在「每张图至多一个框」的约束下，找候选框子集使其覆盖的名单姓名集合
  与名单**恰好相等**（每人一次、不漏不重）。回溯时用 MRV（可选框最少的姓名优先）
  剪枝，最多枚举 1000 个解并在页面提示截断。

## 令牌与失效语义

- 令牌 = `sha256(canonical_json(状态))`，状态仅含用户数据（瞬时标注字段不参与）；
- 所有写接口要求请求头 `X-State-Token` 等于当前令牌，否则返回 `409 Conflict`；
- 每次成功写入：原子替换 `state.json` → 删除 `downloads/*.zip` → 新令牌随响应返回；
- 预览/下载 URL 内嵌令牌，不匹配当前状态时返回 `410 Gone`，前端自动刷新并提示。

## 实测结果

本机环境：Python 3.11（依赖安装在独立目录，系统无 pip/docker），Flask 3.1.3、
Pillow 13.0.0、gunicorn 27.0.1。

1. **自动化测试：25/25 通过**（`unittest`，含 17 个求解器用例 + 8 个 HTTP 用例），
   覆盖：截断淘汰、越界校验、每图一框互斥、不可覆盖姓名诊断、多解枚举与截断标志、
   上传 12 张上限、每图 3 框上限、人脸/裁切框 CRUD、令牌轮换、410/409、ZIP 内容。
2. **gunicorn 真实 HTTP 实测**（样例数据）：
   - 3 张合照、9 个候选框中 2 个故意截断框被标记 `invalid`，求解得到 1 个可行组合，
     覆盖 Alice/Bob/Carol/Dan/Eve/Frank 各一次；
   - `GET /api/download/<token>` 返回 `application/zip`，内含
     `01_Alice-Bob-Carol.png`、`02_Dan-Eve.png`、`03_Frank.png` 与 `manifest.txt`；
   - 预览裁图 PNG 尺寸与候选框像素尺寸一致（实测 590×220），目视包含完整人脸；
   - 名单加入无法覆盖的 Zoe 后：`solvable=false`，诊断指明 Zoe 无有效框，
     下载返回 `409`，按钮停用；
   - 该次修改后旧下载/预览 URL 均返回 `410`，磁盘旧 ZIP 已删除；过期令牌写入返回 `409`；
   - 恢复名单后下载恢复 200；在样例 3 张基础上再传 9 张成功，第 13 张返回
     `400 最多上传 12 张照片`；
   - 首页与静态资源 200，`/healthz` 正常。
3. 前端 JS 通过 `node --check` 语法检查；全部 Python 文件 `py_compile` 通过。

> 注：交付环境没有 Docker 守护进程，`Dockerfile`/`docker-compose.yml` 未在本机实际
> 构建；配置按标准 python:3.12-slim + gunicorn 编写，可在有 Docker 的环境直接
> `docker compose up --build` 验证。

## 余项与已知边界

- 单进程/单 worker 设计：状态文件 + 进程内锁保证同一实例的并发一致性；多 worker 或
  多副本部署需改用数据库/外部锁（当前 Compose 已固定 1 worker）。
- 无鉴权：定位为本地/内网工具，没有用户体系，所有访问者共享同一份状态。
- 人脸框为人工标注（题目要求填写坐标），未集成自动人脸检测。
- 求解器枚举上限 1000 个解，超过后页面只展示首解并提示数量截断；下载始终取首个解。
- 请求体上限 16 MB；图片仅接受 PNG，文件名冲突会被拒绝。
- 下载 ZIP 按当前状态的首个可行组合生成；如需在多个可行组合间切换下载，可后续扩展
  方案选择器（求解器已返回全部枚举结果）。
