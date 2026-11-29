# 合成样例说明

样例数据不需要随仓库携带二进制图片，由应用现场生成（确定性输出）：

- 网页：点击顶部「载入合成样例」；
- 命令行：`python -m app.cli make-sample <数据目录>`。

样例内容（定义见 `app/imaging.py::sample_spec`）：

| 照片 | 尺寸 | 人脸 | 候选裁切框 |
| --- | --- | --- | --- |
| group1.png | 900×500 | Alice、Bob、Carol、Gina（Gina 不在名单） | 1 个三人有效框；1 个**截断 Alice** 的无效框；1 个仅含 Gina 的框 |
| group2.png | 800×480 | Dan、Eve | 双人框 + 两个单人框，均有效 |
| group3.png | 760×460 | Frank、Alice（Alice 的另一张合影） | Frank 单人框、Alice 单人框；1 个**截断 Frank** 的无效框 |

名单为 6 人：Alice、Bob、Carol、Dan、Eve、Frank。该样例用于演示：

1. 截断人脸的框被自动淘汰；
2. 非名单成员（Gina）不影响求解；
3. 同一人出现在多张照片时，「每图至多一框」约束下的组合选择
   （group1 的三人框与 group3 的 Frank 框组合成唯一可行解）。
