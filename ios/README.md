# iPhone 实况照片导入器

这个小工具将网页生成的 JPG 和 MOV 作为同一条实况照片存入苹果「照片」。它通过 Apple PhotoKit 导入两个原始文件，处理过程在手机上完成。 [Apple 开发者文档](https://developer.apple.com/documentation/avfoundation/capturing-and-saving-live-photos)

## 首次安装

需要 Mac 上的 Xcode 和一台运行 iOS 16 或更新版本的 iPhone。

1. 在 Xcode 中打开 `LivePhotoImport.xcodeproj`，选中 `LivePhotoImport` target，在 **Signing & Capabilities** 中选择自己的 Team。如有标识符冲突，修改 Bundle Identifier。
2. 将 iPhone 连接到 Mac，在 Xcode 中选中这台设备并点击运行。按手机上的提示启用开发者模式与调试授权。

## 存入相册

1. 从网页下载 ZIP，在 iPhone 的「文件」App 中轻点 ZIP 解压。
2. 打开「实况照片导入」，轻点「选择文件并存入照片」，从解压后的文件夹同时选中 JPG 和 MOV。
3. 首次导入时允许添加照片。然后打开「照片」，找到新的一项，确认它显示「实况」，长按检查动态效果。

这份工程是供 Xcode 安装的源码。当前云端环境为 Linux，需在 Mac 与 iPhone 上构建和验证导入。

## 只用 iPhone 导入

在 iOS 17 或更新版本上，也可以用 Scripting 3.2.2 或更新版本运行本目录的 `import-live-photo.ts`。脚本只处理你选中的本地文件，再调用系统相册接口。 [中国区 App Store](https://apps.apple.com/cn/app/scripting/id6479691128) · [Scripting 实况照片接口](https://scriptingapp.github.io/zh/guide/Device%20Capabilities/AVCaptureSession%20%26%20Camera%20Control/Live%20Photo/)

1. 安装并打开 Scripting，创建一个脚本项目，把 `import-live-photo.ts` 的内容复制到项目的 `index.tsx` 中。
2. 在「文件」解压网页下载的 ZIP。回到 Scripting 运行脚本，在系统文件选择器中同时选中同一包里的 JPG 和 MOV。
3. 按提示授权照片访问。脚本提示保存后，打开「照片」，检查新项目是否显示「实况」并能长按播放。

如果相册里显示「实况」但长按没有动，先在「文件」里播放 MOV，确认它有动态。然后再运行脚本，**只选择 MOV**。Scripting 会用 iPhone 的媒体组件重建实况照片并另存一项。重建保留网页输出的 2 至 3 秒视频及其中的音轨，封面重新取自视频中间。超过 6 秒的其他视频会截取中间 6 秒。 [Scripting 的视频转实况接口](https://scriptingapp.github.io/guide/Device%20Capabilities/Live%20Photo%20from%20a%20video)

脚本的接口与控制流程在云端核对过，系统相册写入需在 iPhone 上验证。
