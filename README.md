# krkrSdConcat

吉里吉里SD合成工具
由于柚子社新作采用动态SD（分割SD元素在游戏内拼接的方式进行实现），所以SD内容解包后不再是单一图片，而是和立绘文件一样是各部分的图片+规则文件形式组成，所以为了合成SD而有了这个脚本

## 依赖

建议使用 Python 3.10+。

```powershell
python -m venv .venv
.\.venv\Scripts\activate
pip install -r requirements.txt
```

如果需要导出 MP4 或高质量 GIF（动态SD），请额外安装并配置 `ffmpeg` 到 `PATH`。


## 使用方法

默认只输出 PNG（静态逐帧的SD），不生成 WebP/MP4/GIF（动态SD）
对于未解包的mtn文件，可以直接传入解包+合成：

对所有`.mtn`文件:
```powershell
.\krkrSdConcat.exe "\sd*.mtn" --output SD_output_png --skip-existing
```

对指定`.mtn`文件:
```powershell
.\krkrSdConcat.exe "\SD_File" --output SD_output_png --skip-existing
```

对解包好的 `.mtn`，可以直接进行合成：

目录结构：
```Floder
sd*
├─ sd*.json
├─ sd*.resx.json
└─ *.png
```

批量传目录：
```powershell
.\krkrSdConcat.exe "\sd*" --output SD_output_png --skip-existing
```

单个目录：
```powershell
.\krkrSdConcat.exe "\SD_Floder" --output SD_output_png --skip-existing
```

默认输出结构：

```Floder
SD_output
├─ unpacked
│  └─ sd*
│     ├─ sd015.json
│     ├─ sd015.resx.json
│     └─ *.png
└─ SD
   └─ sd*
      ├─ frame_png
      │  ├─ SD*A_A01_T01_N01_frame_000000.png
      │  └─ SD*A_A01_T01_N01_frame_000001.png
      ├─ static_png
      └─ contact_sheet.png
```

## 可选动态格式（效果不好，慎用）

可选导出动态格式：

```powershell
.\krkrSdConcat.exe "SD\sd*.mtn" --output SD_output_media --formats webp,mp4,apng,gif --matte '#000000'
```

可用格式：

- `png`：每帧 PNG，默认，速度优先
- `webp`：动态 WebP
- `mp4`：H.264 MP4，会把透明层合成到 `--matte`
- `apng`：动画 PNG，保留 alpha，但体积较大
- `gif`：通过 ffmpeg palette 流程生成高质量 GIF，失败时回退 Pillow
- `all`：输出所有格式

## 参数

```text
--fps 30                 渲染帧率
--motion NAME            只渲染指定 motion，可重复传入
--skip-existing          跳过已经生成完整输出的 motion
--png-compress-level N   PNG 压缩级别，0-9，越低越快，默认 1
--output DIR             输出目录
--formats LIST           输出格式，默认 png
--gif-width N            GIF 宽度，0 表示保留原尺寸
--matte '#000000'        MP4/GIF 合成透明层时使用的背景色
```


