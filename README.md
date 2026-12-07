# 维修手册改版译审稿交接服务

维修手册改版后，译审员需要从旧审稿中挑出可沿用的英译，整理成 JSON 交接包给排版员。
本服务用 **FastAPI + SQLite** 实现：接收新版条目与可按稿号撤回的旧审稿，按规则预填译文、
生成**内容固定**的交接包，并在每次下载时用现行有效审稿复核全部预填项。

## 业务规则

1. **新版条目**：已有译文的条目照留（`retained`）；空白条目按 `手册号 + 章节 + 原句`
   精确匹配**未撤回**的旧审稿（空译文记录视为无效）。
2. **预填规则**：
   - 有效审稿中译法**唯一** → 预填（`prefilled`），并保留全部支持稿号作为证据；
   - 无任何有效审稿 → 标为缺译（`missing_translation`）；
   - 存在两种及以上译法 → 标为分歧（`conflicting_translation`），列出候选译法，不预填。
3. **包内容固定**：生成时把完整快照写入 SQLite，之后收到新审稿、撤稿都不会改写已生成的包，
   变化只影响下载前的复核结论。
4. **下载闸门**：每次下载重新核对包内**所有预填项**，任一条目出现以下情况即**整包停发
   （HTTP 409）**并列出受影响条目：
   - `not_unique`：译文无法唯一确定（支持审稿被撤光，或出现多种译法）；
   - `mismatch`：现行有效译法唯一，但与包内预填译文不符。
5. **撤稿**：按稿号撤回后，若余下审稿仍能唯一确认包内译文，照常下载；撤稿接口同时返回
   对所有已生成包的预填项影响清单（受影响 / 仍确认 / 无法确认）。

## 启动方式

### Docker Compose（推荐）

```bash
docker compose up --build -d
# 数据持久化在命名卷 handoff-data，容器内 /data/handoff.db
curl http://127.0.0.1:8000/health
```

### 本地直接运行

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload
```

交互式文档：<http://127.0.0.1:8000/docs>

## API 一览

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/entries` | 批量录入/更新新版条目（按 `entry_no` upsert） |
| GET | `/entries` | 查看新版条目 |
| POST | `/manuscripts` | 录入一份旧审稿（稿号唯一，空译文条目自动忽略） |
| GET | `/manuscripts` | 审稿清单（含撤回状态） |
| POST | `/manuscripts/{no}/withdraw` | 按稿号撤回，返回对已生成包的预填影响 |
| POST | `/manuscripts/{no}/reinstate` | 恢复撤回（便于演示/运维） |
| POST | `/packages` | 生成交接包（快照固定） |
| GET | `/packages` | 交接包清单与分类计数 |
| GET | `/packages/{no}` | 查看包快照（不含下载闸门） |
| GET | `/packages/{no}/verify` | 只复核，返回 `downloadable` 与受影响条目 |
| GET | `/packages/{no}/download` | 复核通过才发 JSON；失败返回 409 清单 |

## 交接包 JSON 结构

```json
{
  "package_no": "PKG-3F9A1C2D7B04",
  "created_at": "2026-12-07T09:00:00Z",
  "entry_count": 6,
  "retained_count": 1, "prefilled_count": 2,
  "missing_count": 2, "conflict_count": 1,
  "items": [
    {
      "entry_no": "E02", "manual_no": "M-X1", "chapter": "CH3",
      "source_text": "Remove the retaining bolts.",
      "status": "prefilled",
      "translation": "拆下固定螺栓。",
      "candidate_count": 2,
      "distinct_translations": ["拆下固定螺栓。"],
      "evidence": [
        {"manuscript_no": "MS-A", "translation": "拆下固定螺栓。"},
        {"manuscript_no": "MS-B", "translation": "拆下固定螺栓。"}
      ]
    }
  ]
}
```

停发时 `GET /packages/{no}/download` 返回 409：

```json
{
  "package_no": "PKG-...",
  "downloadable": false,
  "generated_at": "2026-12-07T09:10:00Z",
  "blocked_items": [
    {
      "entry_no": "E03", "reason": "not_unique",
      "package_translation": "检查垫片是否磨损。",
      "current_translations": [],
      "supporting_manuscripts": []
    }
  ]
}
```

## 撤稿影响演示

```bash
# 服务启动后执行（依赖 curl、jq）
bash demo/demo.sh
# 远端服务：BASE_URL=http://host:8000 bash demo/demo.sh
```

演示覆盖：录入 → 生成包（四种分类）→ 正常下载 → 撤回 MS-B 后仍确认照常下载 →
撤回 MS-A 后整包停发并列出 E03 → 恢复后放行 → 新增分歧稿再次停发 → 撤回分歧稿恢复，
并验证整个过程中包快照始终不变。

## 测试

```bash
pip install pytest httpx
python -m pytest tests/ -q
```

## 目录结构

```
app/            FastAPI 应用（database / schemas / services / main）
tests/          端到端 pytest 用例（临时 SQLite，互不污染）
demo/demo.sh    纯 curl+jq 的 API 演示脚本
Dockerfile, docker-compose.yml, requirements.txt
```

## 待办 / 可扩展项

- 目前无鉴权，内网工具定位；如需对外开放应加 API Key 或 OAuth。
- 条目/审稿录入未做批量大小限制与分页，超大数据量需补分页与导入限流。
- 可增加导出历史复核记录（审计日志），目前复核结论仅在下载时实时返回。
