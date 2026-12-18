# 装箱单 PDF 模板版式（对齐赛狐 ERP「FBA货件-装箱信息-导出装箱单」）

每票少收货件生成 **1 页** PDF，文件命名：`{label}_装箱单_{amazonShipmentId}.pdf`。

## 版式结构（自上而下）

1. **头部信息 7 行**（左侧标签 + 右侧值）：
   - 货件编号（`amazonShipmentId`）
   - 货件名称（`name`）
   - 配送地址：`countryCode, stateOrProvinceCode, city, addressLine1, addressLine2, postalCode`
   - 箱子数量（装箱明细箱数）
   - SKU 数量（去重后的 MSKU 行数）
   - 商品数量（全部箱子合计，等于货件头 `quantity`）
   - 制造商（`source.companyName`，为空回退 `source.name`）
2. **明细表表头**：`MSKU | ASIN | FNSKU | 商品装箱量 | 第1箱 | 第2箱 | ... | 第N箱`
3. **SKU 行**：每个 (MSKU, ASIN, FNSKU) 一行；`商品装箱量` 为该 SKU 合计；各箱列填该箱数量，未装箱留空。
4. **合计行**（灰底加粗）：商品装箱量列 = 总件数；各箱列 = 每箱件数合计。
5. **底部 4 行**：`包装箱重量（kg）`、`包装箱长度（cm）`、`包装箱宽度（cm）`、`包装箱高度（cm）`，右侧按箱依次填数值（重量保留 2 位去尾零，尺寸保留 1 位）。

## 自适应规则（`scripts/packing_list_pdf.py`）

- 箱数 ≤ 4：A4 纵向；箱数 > 4：A4 横向。
- 表宽 = 固定列宽（MSKU/ASIN/FNSKU/装箱量）+ `box_w × 箱数`；横向时 `box_w` 自适应压缩，低于 26pt 或 SKU 行高低于 11.5pt 时报错（提示拆表或改模板）。
- 单元格文字超出可用宽度时自动缩小字号（最低约 5.2pt），避免溢出边框。
- 字体：优先 `SKILL_CJK_FONT` / `SKILL_CJK_FONT_BOLD`，否则依次尝试 Windows（msyh/msyhbd、simhei）、macOS（PingFang、STHeiti）、Linux（wqy-zenhei、Noto Sans CJK）。

## 生成后校验（`verify_pdf`）

- 页数 == 1；
- 提取文本中包含：货件编号、全部 MSKU、全部 FNSKU、`第{n}箱` 且不含 `第{n+1}箱`、总件数。
- 生成前 `validate_packing_data` 校验：装箱明细非空、每箱明细非空、msku/asin/fnsku 非空、数量 > 0、同箱 MSKU 不重复、装箱合计 == 货件头 `quantity`、箱数 == `cartonNum`、每箱长宽高重量齐全。
