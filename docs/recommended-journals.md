# 基于当前 Zotero 库的期刊推荐

生成日期：2026-08-26。依据为 867 篇可用文献、805 篇摘要、主题聚类、期刊出现次数和近期兴趣。当前核心画像为：受限水与固液界面摩擦、纳米通道离子输运、石墨烯/碳纳米管/二维材料、分子动力学与 DFT，以及机器学习势和材料 AI。

可直接复制的配置见 [recommended-journals.yaml](recommended-journals.yaml)。

## 推荐策略

- **A 核心主题层（17 本）**：与你库中的主要物理体系和方法直接对应，建议全部启用。
- **B 材料 + AI 交叉层（15 本）**：补足机器学习势、材料发现、二维材料与高影响力材料综合刊，建议全部启用。
- **C 宽口径高水平层（12 本）**：虽然无关文章比例较高，但单篇潜在价值大；按当前决定全部启用，由语义相关性筛选噪声。

## 为什么不是简单取库内出现次数前 30

单纯按次数会把 Science、Nature、PNAS 等宽口径期刊排得很高，也会遗漏 Digital Discovery、Machine Learning: Science and Technology 等与你“材料 + AI”方向高度相关、但因为创刊较新而在历史库中数量偏少的期刊。本清单同时使用历史偏好、主题覆盖和期刊范围，避免两个极端：只追老期刊导致 AI 方向漏检，或开启太多综合刊导致机器候选被噪声淹没。

## 从库内分布得到的强证据

- The Journal of Chemical Physics：75 篇。
- Nature Communications：74 篇，但属于宽领域期刊，因此放在交叉层末端。
- ACS Nano：36 篇。
- Nano Letters：26 篇。
- The Journal of Physical Chemistry Letters：25 篇。
- The Journal of Physical Chemistry C：至少 24 篇，另有 6 篇名称别名记录。
- npj Computational Materials：19 篇。
- Nature Nanotechnology：21 篇。
- Nature Materials：19 篇。
- Journal of Chemical Theory and Computation：17 篇。
- Physical Chemistry Chemical Physics：至少 18 篇，另有 5 篇名称别名记录。

## 建议的第一次运行方式

当前启用 A+B+C 共 44 本，保持：

```yaml
screening:
  machine_candidate_limit: 40
  daily_limit: 10
  max_per_journal: 4
```

观察一周 `machine_candidates.json`：如果前 40 名经常被某一本综合刊占据，优先调整 `machine_max_per_journal` 或机器阈值，而不是关闭整类高水平期刊。
