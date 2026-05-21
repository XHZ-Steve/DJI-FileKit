# DJI-FileKit

一个用 PySide6 写的大疆（DJI）相机媒体文件美观管理小工具。主要用来解决大疆设备（如 Action / Mavic）拍摄后，各种 `.MP4`、`.LRF`（低码率预览）、`.THM`（缩略图）零碎文件堆在一起不好删除整理的问题。

---

## 📷 软件界面

**MicaAlt**

![image-20260521220930993](C:\Users\xihao\AppData\Roaming\Typora\typora-user-images\image-20260521220930993.png)
**Mica**

![image-20260521221048194](C:\Users\xihao\AppData\Roaming\Typora\typora-user-images\image-20260521221048194.png)

**Acrylic**

![image-20260521221154772](C:\Users\xihao\AppData\Roaming\Typora\typora-user-images\image-20260521221154772.png)

**Dark**

![image-20260521221249588](C:\Users\xihao\AppData\Roaming\Typora\typora-user-images\image-20260521221249588.png)

---

## 🛠️ 主要功能

*   **大疆文件自动分组合并**：扫描 `DCIM` 目录，把同一个拍摄片段的原始视频（`.MP4`）、低码率代理（`.LRF`）以及缩略图（`.THM`/`.SCR`）自动聚合在一个条目下。支持一键批量多选删除，干净利落。
*   **滑动多选防抖（不卡顿）**：加入了 200ms 的延迟加载机制。鼠标快速滑动或者长按 Shift 多选文件时，不会频繁触发 OpenCV 读盘和视频解码，彻底解决高码率视频预览导致的界面卡死问题。
*   **图片内存缓存**：照片（`.JPG`）预览改用 Qt 原生异步读取，并且读过一次就进内存缓存，再次点击秒开，不重复读硬盘。
*   **Win11 全景透明**：调用系统 DWM API，支持 **Mica (云母)**、**Mica Alt** 以及 **Acrylic (亚克力)** 背景。优化了失焦逻辑，失去焦点时背景不会变死黑。
*   **轻量化单文件**：所有用户设置（扫描路径、皮肤颜色、透明度）直接存入 Windows 注册表（`HKCU\Software\DJI-FileKit`），打包成单个 `.exe` 后就是纯绿色版，软件目录下没有任何垃圾文件。
*   **细节样式微调**：去掉了 Qt 默认难看的点击虚线框，重绘了滚动条，换成了扁平圆角半透明滑块，光标移上去只有轻微加深，不抢眼。

---

## 🚀 运行与打包

### 依赖库
```bash
pip install PySide6 opencv-python