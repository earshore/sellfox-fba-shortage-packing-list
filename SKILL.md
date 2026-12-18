---
name: sellfox-fba-shortage-packing-list
description: "Pull FBA (STA) shipments from Sellfox (赛狐) OpenAPI, audit declared vs received quantities, and generate one ERP-style packing-list PDF per shortage shipment (status CLOSED and quantityReceived less than quantity). Use when asked to check FBA shipment receiving differences / 少收货件 / 货件收货数量不符, export 装箱单 PDF from ERP packing data, or zip and send packing lists to a Feishu group."
agent_created: true
---

# Sellfox FBA 少收货件装箱单

## 何时使用

- 需要核对 FBA（STA）货件「签收数量 vs 申报/发货数量」，找少收/多收差异；
- 需要把少收（已关闭且签收 < 申报）的货件导出成**一票一份**的 ERP 版式装箱单 PDF；
- 需要按店铺分组打包 zip 并发到飞书群。

## 前置条件

1. Python 3.10+，安装依赖：`pip install -r requirements.txt`（`requests`、`reportlab`、`pypdf`）。
2. 中文字体：脚本会在 Windows（微软雅黑/黑体）、macOS（PingFang/STHeiti）、Linux（文泉驿/Noto CJK）中自动查找；也可用环境变量 `SKILL_CJK_FONT` / `SKILL_CJK_FONT_BOLD` 指向 ttf/ttc。
3. **凭证（不入库）**：复制 `config.example.json` 为 `~/.sellfox_skill/config.json` 并填自己的 `client_id` / `client_secret`；或设环境变量 `SELLFOX_CLIENT_ID`、`SELLFOX_CLIENT_SECRET`（可选 `SELLFOX_PROXY`、`SELLFOX_TOKEN_FILE`、`SELLFOX_MIN_INTERVAL`）。
   - 赛狐 token 接口有 **IP 白名单**，报 `code=40005` 时把出口 IP 加白，或用 `proxy` 固定出口。
   - token 缓存在 `~/.sellfox_skill/token.json`，接口限速 1 req/s（客户端已内置间隔）。
4. 发送飞书需要本机已登录的 `lark-cli`（或设置 `LARK_CLI`），目标群用 `--chat-id oc_xxx` 或 `FEISHU_CHAT_ID` 传入，代码中不含任何群 ID。

## 工作流

### 1) 拉取并核算货件

```bash
python scripts/audit_fba_shipments.py --group 5 --start 2026-01-01 --end 2026-12-18 \
    --out output/5组_fba_shipments.json
# 或按店铺 ID： --shop-ids 10001,10002
# 不传 --group/--shop-ids 则拉全店
```

- `--group 5` 会从 `/api/shop/pageList.json` 取名称以 `5-` 开头的店铺，并把 `shopIdList` 传给接口。
- 自动把日期区间切成 ≤29 天的窗口逐页拉取（接口限制 30 天、每页 50 条），按 `amazonShipmentId` 去重。
- 输出 JSON 含 `range / shops / stats / shipments`（`shipments` 为原始详情行，后续步骤直接使用）。stdout 打印汇总与少收清单。

### 2) 生成少收装箱单 PDF（+ zip）

```bash
python scripts/build_packing_lists.py --input output/5组_fba_shipments.json
# 可选：--out-dir dir --zip out.zip --no-zip --shipments FBAxxxx,FBAyyyy --label 5组
```

- 默认筛选：`status == "CLOSED"` 且 `quantityReceived < quantity`（差异 = 签收 − 申报，负数即少收）。
- 每票生成 `{label}_装箱单_{货件编号}.pdf`（单页），写完逐份用 pypdf 回读校验：单页、货件号、全部 MSKU/FNSKU、箱数表头（第 n 箱存在且第 n+1 箱不存在）、总件数。
- 默认输出目录：输入文件同级的 `{label}_少收货件装箱单_{end}/`；zip 默认 `{label}_少收货件装箱单_{票数}票_{end}.zip`；目录内 `_manifest.json` 记录每份 PDF 的箱数/SKU 数/申报量/差异/店铺/仓库等。

### 3) 发送飞书（可选）

```bash
python scripts/send_feishu.py --chat-id oc_xxx \
    --file output/5组_少收货件装箱单_12票_2026-12-18.zip \
    --markdown work/note.md --receipt work/receipt.json --expect "FBA15XXXX,5组"
```

- 文件与说明都会自动转成相对路径再调用 `lark-cli`（它拒绝绝对路径与 `..`）。
- 每个附件/说明使用幂等键防重发；发送后默认用 `im +messages-mget` 回读，校验 message_id、chat_id 与 `--expect` 中的关键字。
- 可加 `--dry-run` 仅打印将执行的命令。

## 口径与关键规则

- **少收**：`status == "CLOSED"` 且 `quantityReceived < quantity`；WORKING/CANCELLED 不参与差异统计。
- 申报（发货）量取货件头 `quantity`（与装箱明细合计相等）；签收量取 `quantityReceived`。
- **装箱明细字段大小写不一致**：`inboundCartonVos[].itemList[]` 用小写 `fnsku`，商品明细 `itemList[]` 用 `fnSku`。生成前 `validate_packing_data` 会强校验非空，缺字段直接报错。
- 仓库取 `shipmentDestination.fulfillmentCenterId`（不在行根）；制造商取 `source.companyName`，为空回退 `source.name`；地址取 `shipmentDestination.destination`。
- 部分货件 `shipSnList` 为空（无关联发货单），不代表未发货；不要用 `shipCount` 判定是否发出。
- 差异为 0 但 SKU 级仍有差异的货件可能是串收，审计 JSON 的 `stats.netZeroSkuMix` 会列出，供人工核查。

## 参考

- 接口、字段与踩坑：`references/api-and-rules.md`
- 装箱单模板版式：`references/packing-list-template.md`

## 安全要求

- 仓库不包含任何 `client_id` / `client_secret` / token / 群 ID / 店铺名单 / 业务数据文件；请勿把它们提交回本仓库。
- 生成的 `output/`、PDF、zip、xlsx 已在 `.gitignore` 中忽略。
