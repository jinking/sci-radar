# V4.1 只读知识投影

生产来源为 `MAN-RUN-FIX03-BSI-PLAN-V2`，Store Digest 为 `1dea0d3cc14ff3815bb162d55a5cc7749b2758411f5a4f304ccdadc298b0d644`。本投影不包含完整生产 Store，不可用于 K3 提交。

- 投影记录 1,362 条，生产记录 1,701 条。
- 165 条值与历史登记快照的字段、研究编号及哈希匹配。匹配不代表当前登记状态。
- 新恢复 46 条有来源和口径支持的事实，其中 28 条来自 CC BY 4.0 论文，10 条为独立表述的 CC BY-NC-ND 论文事实，8 条来自 ClinicalTrials.gov 当前登记。来源及署名位于对应 Fact 和 `indexes/value_review.json`。
- 补充核验恢复 21 条论文事实，累计恢复 67 条。新增中 11 条来自 CC BY、5 条来自 CC BY-NC、5 条来自 CC BY-NC-ND。其他未投影值不属于这 101 条。原文和病例不随包分发。
- 10 人留在研究至随访访视，9 人完成全部四次评估。现有字段不足以将留存直接视为完成随访，故继续隐藏。
- ClinicalTrials.gov 数据标注来源、登记更新日期及投影方式，见其 [使用条款](https://clinicaltrials.gov/about-site/terms-conditions)。CC BY-NC-ND 论文仅提取独立表述的客观事实，不复制原文、图表或表格编排。原文及图表仍受其许可约束。该判断不涵盖第三方权利或所有司法辖区。未知许可和未完成语义审核的值继续隐藏。

## 恢复和查询

需要 Python 3.11 或更新版本。输出路径必须不存在。

```sh
python -B tools/restore_projection.py \
  --archive views/distributable-v4/knowledge.zip \
  --archive-sha256 d07c1d31c86e1a2d474e1855652b0f1322e07679f984d5d47c9fff0d8e6a63ca \
  --manifest-sha256 925fcf1c62cefe95f937548a3b964dabe525d73e6d014bdd15d75bfd622d0028 \
  --output /tmp/sci-radar-v4-view
python -B tools/projection_query.py \
  --view /tmp/sci-radar-v4-view/knowledge \
  --manifest-sha256 925fcf1c62cefe95f937548a3b964dabe525d73e6d014bdd15d75bfd622d0028 \
  --query Balgrist
python -B tools/projection_query.py \
  --view /tmp/sci-radar-v4-view/knowledge \
  --manifest-sha256 925fcf1c62cefe95f937548a3b964dabe525d73e6d014bdd15d75bfd622d0028 \
  --trace FACT-B02-3334BCF38B468B8
```

恢复后浏览 `knowledge/README.md`、`knowledge/indexes/catalog.md` 和各主体、研究页面。使用 `--hidden` 查看未显示值的原因。校验哈希须从经过审核的提交或独立发布记录取得。

## 批量审核

`tools/evidence_review.py` 按 Evidence 聚合 Fact。人工审核文件须提供独立确认的 SHA-256。工具检查身份、快照哈希和明确的医学及分发决定。工具不根据数字匹配批准事实。

```sh
python -B tools/evidence_review.py --projection /tmp/sci-radar-v4-view/knowledge --output /tmp/sci-radar-evidence-inventory.json
```

`tools/evidence_fetch.py` 仅从显式列出的受支持 HTTPS 来源获取资料。使用仓库外的私有缓存。缓存按内容哈希校验，重复执行复用已验证文件。使用 `--refresh` 获取新版本。禁止将缓存原件提交 Git。访问失败须记录并人工复核。

事实与表达的区分见 [美国版权局说明](https://www.copyright.gov/help/faq/faq-protect.html)。CC 许可见 [CC BY-NC-ND 4.0](https://creativecommons.org/licenses/by-nc-nd/4.0/)。

## V4.1 补充核验

21 条新增事实经 PMC 全文 XML 或 Europe PMC 所载发表摘要核对。CC BY-NC 与 CC BY-NC-ND 内容仅展示独立表述的事实，不分发原文、图表或排版。适用权利及第三方材料仍需审核。全文中 34 人完成研究的记录继续隐藏，待确认是否符合指定随访字段。

## GitHub 直接浏览

[当前只读 Wiki 和知识目录](browse/knowledge/README.md) 与 `knowledge.zip` 逐字节一致。可直接读取主体、研究、时间线、Intelligence、索引及已投影的 Fact 和 Evidence 元数据。历史原始快照、病例及受限原件未包含在此目录。此目录不能恢复完整生产 Store。

验证目录与固定归档一致

```sh
python -B -m unittest discover -s tests -p test_browsable_projection.py -v
python -B tools/projection_query.py --view views/distributable-v4/browse/knowledge --manifest-sha256 925fcf1c62cefe95f937548a3b964dabe525d73e6d014bdd15d75bfd622d0028 --query Balgrist
```
