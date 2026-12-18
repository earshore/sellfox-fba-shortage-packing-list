# sellfox-fba-shortage-packing-list

> WorkBuddy / Agent Skill：从赛狐（Sellfox）开放平台拉取 FBA（STA）货件，核对「签收数量 vs 申报数量」，为每一票**少收货件**生成 ERP 版式的单页装箱单 PDF，并可按组打包发到飞书群。

## 功能

1. **`scripts/audit_fba_shipments.py`**：按店铺组/店铺 ID + 日期区间拉取货件详情（自动切 ≤29 天窗口、逐页翻页、按货件号去重），输出含 `stats` 与全部货件明细的审计 JSON，并打印少收清单。
2. **`scripts/build_packing_lists.py`**：筛选 `status == CLOSED` 且 `quantityReceived < quantity` 的货件，逐票生成 `{label}_装箱单_{货件号}.pdf`（单页），逐份回读校验；支持 zip 打包与 `_manifest.json`。
3. **`scripts/send_feishu.py`**：用本机 `lark-cli` 把 zip/PDF 与说明 markdown 发到指定飞书群，发送后自动回读校验。
4. **`scripts/sellfox_client.py` / `scripts/packing_list_pdf.py`**：可复用的签名客户端与 PDF 渲染/校验模块。

## 安装

### 方式 A：作为 WorkBuddy 技能安装

将本仓库目录放到 WorkBuddy 技能目录（目录名可保持 `sellfox-fba-shortage-packing-list`）：

```bash
git clone <repo-url> ~/.workbuddy/skills/sellfox-fba-shortage-packing-list
```

（Windows 为 `C:\Users\<你>\.workbuddy\skills\sellfox-fba-shortage-packing-list`，克隆后重启/刷新技能列表即可。）

### 方式 B：直接命令行使用

```bash
git clone <repo-url> && cd sellfox-fba-shortage-packing-list
pip install -r requirements.txt
```

## 配置（凭证不入库）

任选其一：

1. 环境变量：
   ```bash
   SELLFOX_CLIENT_ID=xxxx
   SELLFOX_CLIENT_SECRET=xxxx
   # 可选：SELLFOX_PROXY=http://host:port、SELLFOX_TOKEN_FILE=...、SELLFOX_MIN_INTERVAL=1.05
   ```
2. 配置文件：复制 `config.example.json` 为 `~/.sellfox_skill/config.json` 并填写 `client_id` / `client_secret`。

说明：
- 赛狐 token 接口有 **IP 白名单**；报 `code=40005` 时需将出口 IP 加白，或配置固定出口的 `proxy`。
- 接口限速 1 req/s，客户端已自动节流；token 缓存在 `~/.sellfox_skill/token.json`。
- 飞书发送依赖本机已登录的 `lark-cli`（或通过 `LARK_CLI` 指定），目标群用 `--chat-id oc_xxx` 传入，代码不内置任何群 ID。
- PDF 中文字体自动查找系统字体（微软雅黑/黑体、PingFang、文泉驿/Noto CJK）；也可用 `SKILL_CJK_FONT`、`SKILL_CJK_FONT_BOLD` 指定。

## 快速开始

```bash
# 1) 拉取并核算（示例：5 组的 2026 全年货件）
python scripts/audit_fba_shipments.py --group 5 --start 2026-01-01 --end 2026-12-18 \
    --out output/5组_fba_shipments.json

# 2) 生成少收装箱单 PDF + zip
python scripts/build_packing_lists.py --input output/5组_fba_shipments.json

# 3) 发到飞书群（可选）
python scripts/send_feishu.py --chat-id oc_xxxxxxxx \
    --file output/5组_少收货件装箱单_12票_2026-12-18.zip \
    --markdown work/note.md --receipt work/receipt.json --expect "FBA15XXXX"
```

## 目录结构

```
sellfox-fba-shortage-packing-list/
├── SKILL.md                          # Agent Skill 说明（触发场景、工作流、口径）
├── README.md
├── requirements.txt
├── config.example.json               # 配置模板（不含真实凭证）
├── references/
│   ├── api-and-rules.md              # 接口签名、字段、核算口径、踩坑
│   └── packing-list-template.md      # 装箱单版式与自适应规则
└── scripts/
    ├── sellfox_client.py             # 签名 + token 缓存 + 限速（凭证仅来自环境变量/本地配置）
    ├── audit_fba_shipments.py        # 拉取货件 + 差异审计
    ├── packing_list_pdf.py           # 数据校验 + PDF 生成 + pypdf 回读校验 + zip
    ├── build_packing_lists.py        # CLI：筛选少收 → 生成 PDF/zip
    └── send_feishu.py                # lark-cli 发送 + 回读校验
```

## 口径速览

- **少收**：`status == CLOSED` 且 `quantityReceived < quantity`；差异 = 签收 − 申报（负数为少收）。
- 申报（发货）量取货件头 `quantity`（与装箱明细合计一致）；`WORKING` / `CANCELLED` 不参与差异统计。
- 装箱明细里 FNSKU 字段是小写 `fnsku`，商品明细里是 `fnSku`；仓库在 `shipmentDestination.fulfillmentCenterId`；制造商 `source.companyName` 为空时回退 `source.name`。
- 更多细节见 `references/api-and-rules.md`。

## 安全

- 本仓库**不包含**任何真实 `client_id` / `client_secret` / access token / 飞书群 ID / 店铺名单 / 业务数据。
- `output/`、PDF、zip、xlsx、本地配置与 token 均已写入 `.gitignore`，请勿强制提交。
