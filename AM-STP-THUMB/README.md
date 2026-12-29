# STEP 缩略图（AM-STP-THUMB）

AssetManager 官方**缩略图兼容插件**：为 `.stp`（STEP 三维模型，ISO 10303-21）显示缩略图。
按「一个后缀一个插件」约定，本插件只负责 `stp`。

## 它怎么出图

宿主在内置 / 系统链路失败后按 `bindings.thumb` 调本插件（hook `thumb`，见 AssetManager
`docs/plugins.md` §18.3）。本插件不依赖 CAD 内核，直接读 STEP 文本里的 BREP 几何：

1. 解析 `CARTESIAN_POINT`（点）、`VERTEX_POINT`（顶点 → 点）、`EDGE_CURVE`（边 → 两个顶点 + 曲线）；
2. 直线 / 样条边按两端点连线；**圆弧边**按 `CIRCLE` + `AXIS2_PLACEMENT_3D` + `DIRECTION`
   采样成真实圆弧（不再是一根弦），整圆同样支持；
3. 等轴测投影：`u = (x−y)·cos30°`，`v = (x+y)·sin30° − z`；
4. 2 倍超采样画线 → 盒式下采样抗锯齿 → 浅底深线正方形 PNG（边长 = 宿主传入的 `px`，128–640）。

没有 `EDGE_CURVE` 时退回把顶点画成散点；完全没有几何时回 `ok:false`。

## 支持与限制

- 只画**线框**（不含隐藏线消除、材质、着色）；
- 支持 AP203 / AP214 / AP242 等以 BREP 表示的 STEP；纯 tessellated（只有三角网格、没有
  EDGE_CURVE）的文件若不包含 VERTEX_POINT 会失败；
- 单文件上限 160 MB；边数超过 3 万时均匀抽样绘制（保证 12 秒超时内完成）；
- 纯 Python 标准库（re / math / zlib / struct）、零第三方依赖、不联网。

## 自测

```bash
python -m unittest discover -s tests
```
