# 实况照片工坊

上传动态 GIF 或视频，选择 2–3 秒的片段，生成保留原始动作的实况照片。从选定起点到素材末尾不足所选时长时，会循环这段动作。预览成片后，可以下载含配对 JPEG 和 MOV 的 ZIP。每个文件最多 100 MB，成品链接有效期为 30 分钟。原始文件在转换结束后清除。

## 运行服务

需要 Python 3.12、FFmpeg 和 ffprobe。构建容器会安装这些依赖。

```sh
docker build -t live-photo-studio .
docker run --rm -p 3000:3000 live-photo-studio
```

也可以直接运行。

```sh
python -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m uvicorn server:app --host 0.0.0.0 --port 3000 --no-access-log
```

保持单个应用进程。上传和结果文件使用实例临时存储，重启后旧下载链接失效。部署到可长期运行的容器平台时，用该平台的 HTTPS 和访问控制，并允许对应的请求体大小及转换时间。

## 导入苹果「照片」

1. 从网页下载并解压 ZIP，保留同名的 JPG 和 MOV。
2. iPhone 可以用 [Scripting 脚本](ios/README.md#只用-iphone-导入)或随附的 [iOS 导入器](ios/README.md)，一次选择两个文件并通过系统相册接口保存。Scripting 也支持只选 MOV，在 iPhone 上重新生成实况照片。原生导入器需要 Mac 上的 Xcode。
3. 使用 Mac 时，一起将 JPG 和 MOV 导入系统「照片」，确认只生成一个带「实况」标记的项目，再用 iCloud 照片同步到 iPhone，或从「照片」通过隔空投送共享。

部分 iOS 版本在「文件」中同时选中两个文件后，可以通过分享菜单存入照片。请以「照片」中是否只出现一个可长按播放的「实况」项目确认结果。Apple 的配对保存接口见 [Capturing and saving Live Photos](https://developer.apple.com/documentation/avfoundation/capturing-and-saving-live-photos)。
