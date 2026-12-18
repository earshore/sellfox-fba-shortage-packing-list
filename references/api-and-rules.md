# Sellfox OpenAPI 与核算规则（FBA / STA 货件）

## 1. 鉴权与签名（已实测）

- Base：`https://openapi.sellfox.com`
- Token：`GET /api/oauth/v2/token.json?client_id=..&client_secret=..&grant_type=client_credentials`
  - 成功：`code == 0`，`data.access_token`，`data.expires_in` 为毫秒（约 24h）。
  - `code == 40005`：出口 IP 不在白名单，`msg` 中含来源 IP；加白或配置固定出口代理。
  - `code == 40001`：token 失效，客户端会自动重取并重试一次。
- 业务请求：`POST https://openapi.sellfox.com<PATH>`，query **仅**传：
  `access_token, client_id, timestamp(ms), nonce, sign`
  - 多传 `method` 等参数会验签失败（`40011`）。
  - `sign_str` = 下列 6 项按参数名字典序用 `&` 连接：
    `access_token=..&client_id=..&method=post&nonce=..&timestamp=..&url=<PATH>`
  - `sign = HMAC-SHA256(key=client_secret, sign_str).hexdigest()`
- 限速约 1 req/s；`sellfox_client.py` 已内置 `min_interval`。

## 2. 用到的接口

### 2.1 `POST /api/inbound/shipment/page.json`（STA 货件列表，可选）

- 参数：`createTimeStart` / `createTimeEnd`（格式 `yyyy-MM-dd HH:mm:ss`）、`pageNo`、`pageSize`（≤50）、可选 `shopIdList`。
- 返回 `data: {pageNo, pageSize, totalPage, totalSize, rows}`。
- 本技能主流程不依赖此接口，仅在需要轻量列表时使用。

### 2.2 `POST /api/inbound/shipment/detailsPage.json`（货件详情，主数据源）

- 参数：
  - `createTimeStart`、`createTimeEnd`：`yyyy-MM-dd HH:mm:ss`，**时间跨度不得超过 30 天**（超过报 40014）。
  - `pageNo`（从 1 开始）、`pageSize`（**最大 50**，否则 40014）。
  - 可选 `shopIdList: [int]`（会与店铺过滤取交集；单传 `shopIds` 字符串会 40014）。
- 返回 `data: {pageNo, pageSize, totalPage, totalSize, rows}`，`rows[]` 即货件详情。
- 行内关键字段：
  - 基本：`amazonShipmentId`、`shopId`、`shopName`、`marketplaceId`、`name`、`status`（已见 `CLOSED` / `WORKING` / `CANCELLED`，也可能出现 `RECEIVING` 等在途状态；只有 `CLOSED` 纳入差异统计）、`createTime`、`updateTime`、`shippedDate`
  - 数量：`quantity`（申报量）、`quantityReceived`（签收量）、`cartonNum`（箱数）、`boxQuantity`、`weight`、`volume`
  - 发货：`shipSnList`（可能为 null）、`shipmentDestination.fulfillmentCenterId`（仓库）、`shipmentDestination.destination`（地址）
  - 货主/发货方：`source.companyName`（可能为 null）、`source.name`
  - 商品明细：`itemList[]`：`msku`、`asin`、`fnSku`（注意大写 S）、`title`、`quantity`、`quantityReceived`、`shipCount`
  - 装箱明细：`inboundCartonVos[]`：`length`、`width`、`height`、`weight`、`itemList[]`（`msku`、`asin`、`fnsku` 小写、`quantity` 或 `boxQuantity`）
- 经验：**`itemList` 的 `quantity` 合计 = 货件头 `quantity` = 装箱明细合计**；`quantityReceived` 合计 = 货件头 `quantityReceived`。可用作一致性断言。

### 2.3 `POST /api/shop/pageList.json`（店铺列表）

- 参数 `pageNo`、`pageSize`（≤50 稳定）。
- 返回 `rows[]`：`id`、`name`、`sellerId`、`region`、`marketplaceId`、`adStatus`、`status`。
- 店铺按名称前缀分组（如 `5-XXX-DE`），脚本用 `^{group}-` 正则匹配并取 `id` 作为 `shopIdList`。
- 注意：`rows[].id` 是字符串，货件行里的 `shopId` 是整数。

## 3. 核算口径

- **少收（shortage）**：`status == "CLOSED"` 且 `quantityReceived < quantity`；差异 = `quantityReceived - quantity`（负数为少收，正数为多收）。
- 只对 `CLOSED` 做差异统计；`WORKING`（在途/待签收）、`CANCELLED`（已取消）单独列出，不计入差异率。
- SKU 级差异：`itemList[]` 中 `quantityReceived != quantity` 的行。
- 货件级差异为 0 但 SKU 级有差异 → 疑似同票内串收或跨货件错归，值得人工向亚马逊核实。
- 聚合统计必须同时给出申报/签收/净差/票数/行数，避免只说「少收 x 件」而缺少分母。
- 站点归属优先看 `shopName` 后缀（`-DE`/`-ES`/`-IT` 等），不要凭 marketplaceId 硬编码映射。
- 样例校验（通用不变量）：
  - 所有 CLOSED 票：`sum(quantity) == sum(quantityReceived) + sum(diff)`
  - 少收票差异和 + 多收票差异和 == 全部 CLOSED 净差
  - 每票 `sum(itemList.quantity) == 货件头 quantity`

## 4. 踩坑清单

| 问题 | 现象 | 处理 |
| --- | --- | --- |
| `detailsPage` 日期格式 | 传 `yyyy-MM-dd` 报 40014 | 传 `yyyy-MM-dd HH:mm:ss` |
| `detailsPage` 时间跨度 | 超过 30 天报 40014 | 切成 ≤29 天窗口，循环翻页，按 `amazonShipmentId` 去重 |
| `pageSize` | >50 报 40014 | 固定 50 |
| 装箱明细 FNSKU 为空 | 读取 `fnSku` 得空串 | 装箱明细用 `fnsku`，回退 `fnSku`；生成前强校验 |
| 仓库字段取不到 | 行根无 `fulfillmentCenterId` | 取 `shipmentDestination.fulfillmentCenterId` |
| 制造商为空 | `source.companyName` 为 null | 回退 `source.name` |
| `shipSnList` 为 null | 误判未发货 | 发货量以 `quantity` 为准，不看 `shipCount` |
| token 40005 | 出口 IP 变化 | 加白新 IP 或 `proxy` 固定出口 |
| 签名 40011 | query 里多传 `method` | query 只传 5 个字段 |
| lark-cli 路径 | `--file` / `--markdown @path` 拒绝绝对路径与 `..` | 切到所有文件的公共祖先目录，传 `./相对路径` |
| lark-cli 幂等键 | 超过 50 字符报错 | `send_feishu.py` 自动截断到 50 字符 |
