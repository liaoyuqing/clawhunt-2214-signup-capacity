# 活动报名提交接口 · S3-MINI-054（工单 2214）

`POST /api/mini/events/{event_id}/signups` 的完整实现：名额并发扣减、候补入队、闭门会待审核、
`Idempotency-Key` 重放、电子票号与领域事件。测试在真实 PostgreSQL 16 与真实 Redis 上运行，
并发用例用 50 个并发 HTTP 请求打同一个名额为 10 的活动。

## 技术栈

| 层 | 选型 |
| --- | --- |
| 语言/框架 | Python 3.11、FastAPI 0.115、Pydantic 2.10 |
| 数据访问 | SQLAlchemy 2.0（同步 Session）、Alembic 1.14 |
| 数据库 | PostgreSQL 16（`psycopg` 3 驱动，连接级锁超时） |
| 幂等存储 | Redis（`SET NX` 抢占 + 24h 结果 TTL），无 Redis 时回退进程内实现 |
| 测试 | pytest 8 + httpx `ASGITransport`（进程内真并发，不经网络端口） |

## 目录结构

```
app/
  api/mini_signups.py        路由、每请求一个 Session、Idempotency-Key 头处理
  services/signup_service.py 领域服务：锁、名额、候补、审核、票号、幂等、事件
  models.py                  members / events / event_form_questions / signups / tickets
  idempotency.py             IdempotencyStore 协议 + Redis 实现 + 进程内实现
  events.py                  进程内事件总线（生产替换点）
  errors.py                  领域错误与答案校验错误
  auth.py                    迷你端身份头解析（鉴权桩，见「已知缺口」）
  schemas.py                 请求/响应模型（答案 extra=forbid）
  db.py                      引擎与会话工厂（UTC、lock_timeout、statement_timeout）
migrations/versions/0001_signup_core.py   5 张表与全部索引/约束
tests/                       40 个用例，按 AC 分文件
scripts/                     可独立复跑的证据脚本（环境、AC1、AC2）
docs/evidence/               真跑日志（UTF-8）
```

## 快速开始

```bash
python -m venv .venv && . .venv/Scripts/activate   # Windows PowerShell: .venv\Scripts\Activate.ps1
pip install -r requirements.txt

# PostgreSQL 16 与 Redis 的连接串从环境变量读取；口令里的保留字符要百分号编码
export DATABASE_URL="postgresql+psycopg://APP_USER:<PASSWORD>@<HOST>:5432/DB_NAME"
export REDIS_URL="redis://CACHE_HOST:6379/0"

alembic upgrade head
uvicorn app.main:create_app --factory --port 8000
```

`REDIS_URL` 缺省时幂等结果只保存在进程内，仅适合单进程本地调试。

测试：

```bash
export TEST_DATABASE_URL="$DATABASE_URL"
python -m pytest -v            # 会 DROP SCHEMA 后重建，必须指向专用测试库
python scripts/ac1_concurrency.py
python scripts/ac2_idempotency.py
python scripts/capture_environment.py
```

## 接口

请求头：

- `X-Member-Id`：会员 id（必填，缺失返回 409 `NEED_AUTH`）
- `X-Org-Id` / `X-Site-Id`：租户与站点（当前仅透传，见「已知缺口」）
- `Idempotency-Key`：可选，≤200 字符，超出返回 400 `INVALID_IDEMPOTENCY_KEY`

请求体：

```json
{
  "answers": [{"question_id": "<uuid>", "value": "任意文本或选项"}],
  "edited_profile": {"name": "张三", "company": "示例企业", "title": "负责人"}
}
```

成功响应 `201`（首次）或 `200` + `Idempotency-Replay: true`（重放）：

```json
{"signup_id": "<uuid>", "status": "confirmed|waitlisted|pending_review", "waitlist_seq": null, "ticket_id": "<uuid>"}
```

`waitlist_seq` 始终存在（非候补为 `null`），`ticket_id` 仅在 `confirmed` 时出现。

错误码：

| HTTP | code | 触发条件 |
| --- | --- | --- |
| 400 | `INVALID_IDEMPOTENCY_KEY` | 幂等键超过 200 字符 |
| 404 | `EVENT_NOT_FOUND` | 活动不存在或已软删 |
| 409 | `NEED_AUTH` | 缺少/无效会员身份 |
| 409 | `EVENT_ENDED` | 活动未发布或已结束 |
| 409 | `SIGNUP_CLOSED` | 报名开关关闭或不在报名窗口内 |
| 409 | `ALREADY_SIGNED` | 同一会员已有活跃报名（含并发竞态） |
| 409 | `FULL` | 满员且关闭候补 |
| 409 | `WAITLIST_CONFLICT` | 候补序号被并发写入抢占 |
| 409 | `SIGNUP_NOT_PENDING_REVIEW` | 只有待审核报名可确认 |
| 409 | `SIGNUP_NOT_ACTIVE` | 已取消的报名不能再次取消 |
| 503 | `TICKET_NO_EXHAUSTED` | 票号连续碰撞超过重试次数 |
| 422 | `INVALID_ANSWERS` | 答案/资料不合法，`errors[].question_id` 指向具体题目 |

## 关键设计

### 并发与锁

每个写路径都在同一个数据库事务内，并且第一步就是 `SELECT ... FROM events WHERE id = :id FOR UPDATE`
（`signup_service._lock_event`）：

1. 活动行锁把所有报名写入串行化，名额判断、候补序号、插入、发票都读同一份稳定快照；
2. 锁顺序固定为「先 events 后 signups」（`_confirm_in_transaction`、`_cancel_in_transaction` 也是先锁活动再锁报名），
   不存在反向加锁，死锁环从协议上被排除；
3. 连接建立时注入 `-c lock_timeout=8000 -c statement_timeout=15000`，排队过久会快速失败而不是无限挂起；
4. 数据库层还有部分唯一索引兜底：`uq_signups_active_member` 只约束活跃状态，
   `uq_signups_waitlist_seq` 只约束候补行。即使有人绕过服务直接写库，或未来拆成多实例，
   `IntegrityError` 也会被映射成 `ALREADY_SIGNED` / `WAITLIST_CONFLICT`，不会产生重复报名或重复序号。

50 并发实测（名额 10、候补开启）：40 个请求在活动行锁上依次通过，`confirmed=10`、`waitlisted=40`、
`waitlist_seq` 恰好 `1..40`、10 张票号互不相同，无超卖。

### 幂等

- 缓存键：`idem:{event_id}:{member_id}:{sha256(key)[:32]}`，同一个键换会员/活动不会串结果；
- 先读结果：命中直接回放（200 + `Idempotency-Replay: true`），不进入事务；
- 未命中先 `SET NX` 抢锁（30s），抢不到说明同键请求在途：最多轮询 5s 等结果，超时返回 409 `IDEMPOTENCY_IN_PROGRESS`；
- 事务提交成功后才写结果（TTL 24h）；写结果失败只记日志，不回滚已提交的报名；
- 快照内容与首次响应完全一致，重放返回同一个 `signup_id`。

真实 Redis 上重放 3 次：`201` → `200` → `200`，库里只有 1 条报名、1 个 `signup_id`。

### 闭门会与审核

`events.mode = closed_door` 时提交一律落在 `pending_review`：不占名额、不发票、`confirmed` 计数不变。
工作台调用领域函数：

- `confirm_signup(signup_id, reviewed_by)`：先锁活动行再锁报名行；名额未满 → `confirmed` 并发票；
  满员且开候补 → `waitlisted` 并分配下一个序号；满员且关候补 → 409 `FULL`，报名保持 `pending_review`；
- `cancel_signup(signup_id, cancelled_by)`：取消已确认报名后，自动把 `waitlist_seq` 最小的候补提升为
  `confirmed` 并补发票。

### 表单校验与隐私

- 答案按活动已发布表单校验：`REQUIRED`、`TOO_LONG`、`INVALID_OPTION`、`INVALID_TYPE`、
  `UNKNOWN_QUESTION`、`DUPLICATE_ANSWER`、`DUPLICATE_OPTION`；
- 422 响应体固定含 `code`、`question_ids`、`errors[]`，每条错误都带 `question_id`，前端可直接定位题目；
- `form_snapshot` 是白名单结构：`profile_prefill`/`profile_edited` 只允许 name/company/title，
  `answers` 只收非 `is_contact` 题目，另有 `captured_at`；不含 phone/email/wechat 命名的键；
- `edited_profile` 用 Pydantic `extra=forbid`，夹带 `phone` 等字段直接 422。

### 电子票

`EV` + 10 位、字母表去掉易混的 `0/O/1/I`；`tickets.ticket_no` 唯一索引兜底；发票在 savepoint 内进行，
碰撞后重试 3 次，仍失败返回 503 `TICKET_NO_EXHAUSTED` 并回滚整个报名事务，不会留下半条记录。

### 领域事件

报名提交并 commit 之后，向 `app.state.event_bus` 发布 `signup.created`：

```json
{"signup_id": "<uuid>", "event_id": "<uuid>", "status": "confirmed|waitlisted|pending_review"}
```

事件在事务外发布（失败只记日志，不影响已提交的报名）。接到真实消息队列/outbox 的替换点就是这里：
`create_app(event_bus=...)` 注入即可，路由与领域逻辑不需要改。

## AC 对照

| AC | 结论 | 自动化用例 | 证据 |
| --- | --- | --- | --- |
| 并发 50 → 10 confirmed、其余候补、序号连续 | 通过 | `tests/test_ac1_concurrency.py` | `docs/evidence/ac1-concurrency.log` |
| 同 Idempotency-Key 重放 3 次只 1 条记录 | 通过 | `tests/test_ac2_idempotency.py` | `docs/evidence/ac2-idempotency.log` |
| 闭门会 → `pending_review` 且 confirmed 数不变 | 通过 | `tests/test_ac3_closed_door.py` | `docs/evidence/pytest-run.log` |
| 缺必填答案 422 且错误体指出题目 id | 通过 | `tests/test_ac4_answer_validation.py` | `docs/evidence/pytest-run.log` |
| 响应 JSON 递归无 phone/email/wechat 键 | 通过 | `tests/test_ac5_pii.py` | `docs/evidence/pytest-run.log` |

补充用例覆盖：审核确认/满员转候补/取消后提升（`tests/test_confirm_signup.py`）、全部 409 分支
（`tests/test_domain_rules.py`）、票号碰撞与回滚（`tests/test_ticket_collision.py`）、
部分唯一索引与约束名（`tests/test_partial_unique_index.py`）。

## 证据

| 文件 | 内容 |
| --- | --- |
| `docs/evidence/environment.txt` | Python/依赖版本、`PostgreSQL 16.16`、隔离级别、迁移版本、`signups` 的索引定义、Redis 版本 |
| `docs/evidence/pytest-run.log` | 40 个用例逐条结果（全部通过） |
| `docs/evidence/ac1-concurrency.log` | 50 并发实测：状态码、名额、候补序号、票号、6 项断言 |
| `docs/evidence/ac2-idempotency.log` | Redis 后端下 3 次重放：HTTP 码、`Idempotency-Replay`、数据库行数 |

日志由 `scripts/` 下脚本直接产出，未手工编辑。

## 已知缺口

- **鉴权是桩**：会员身份取自 `X-Member-Id` 头，尚未接入 S2-IAM 的令牌校验；生产必须换成签名令牌并校验租户。
- **`X-Org-Id`/`X-Site-Id` 未参与校验**：数据行使用活动自带的 org/site，跨租户越权需在鉴权层堵住。
- **Redis 版本较旧**：验证环境是 3.0.504，仅用到 `SET NX EX` 与 TTL；生产建议 6.x+ 并开启持久化，避免结果丢失后重复提交退化为 409 `ALREADY_SIGNED`。
- **并发压测规模有限**：50 并发在本机进程内 + 隧道连接的真 PG16 上跑（21.86s，主要是串行排队与 RTT），未在 4 核云库上做更高并发/更长压测。
- **进程内事件总线**：没有 outbox 表，进程崩溃会丢事件；接入 MQ 时建议改为事务内写 outbox + 异步投递。
- **轮询等待占用工作线程**：同键并发时 `_await_cached` 用 100ms 间隔轮询，最坏占用一个请求线程 5s；高并发同键场景应换成 Redis 阻塞读或异步等待。
- **工作台接口未实现**：只提供 `confirm_signup`/`cancel_signup` 领域函数，审核列表、权限、操作审计属于工作台范围。
- **无 CI 配置与限流**：仓库未附 CI 流水线，接口层也未做速率限制。

## 安全说明

- 仓库与日志不含任何真实凭据；`.env.example` 只有示例值。
- 日志不打印连接串；错误响应不回显数据库细节。
- `form_snapshot` 与响应体都不携带联系方式字段，联系方式只留在会员目录表。
