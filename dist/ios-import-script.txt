import { Script } from "scripting"

async function run() {
  try {
    if (typeof Photos.saveLivePhoto !== "function") {
      throw new Error("请将 Scripting 更新到 3.2.2 或更新版本。")
    }

    const files = await DocumentPicker.pickFiles({
      types: ["public.jpeg", "com.apple.quicktime-movie"],
      allowsMultipleSelection: true,
    })
    if (!files.length) return

    const imagePath = files.find(path => /\.jpe?g$/i.test(path))
    const videoPath = files.find(path => /\.mov$/i.test(path))
    if (!videoPath || files.length > 2 || (files.length === 2 && !imagePath)) {
      throw new Error("请选择同一个下载包里的 JPG 和 MOV，或只选 MOV 重新生成实况照片。")
    }
    if (!imagePath && (typeof LivePhoto === "undefined" || typeof LivePhoto.createFromVideo !== "function")) {
      throw new Error("当前 Scripting 版本不支持从视频重新生成实况照片，请更新 App。")
    }

    const folder = `${FileManager.temporaryDirectory}/live-photo-${Date.now()}-${Math.random().toString(36).slice(2)}`
    await FileManager.createDirectory(folder)
    try {
      let photo = `${folder}/live-photo.jpg`
      let movie = `${folder}/live-photo.mov`
      if (imagePath) {
        await FileManager.copyFile(imagePath, photo)
        await FileManager.copyFile(videoPath, movie)
      } else {
        const source = `${folder}/source.mov`
        await FileManager.copyFile(videoPath, source)
        const pair = await LivePhoto.createFromVideo({
          videoPath: source,
          maxDuration: 6,
          imageOutputPath: photo,
          videoOutputPath: movie,
        })
        photo = pair.imagePath
        movie = pair.videoPath
      }
      await Photos.saveLivePhoto({ imagePath: photo, videoPath: movie, shouldMoveFile: false })
    } finally {
      await FileManager.remove(folder).catch(error => console.error("无法清理临时目录", error))
    }

    await Dialog.alert({
      title: "已存入照片",
      message: "打开「照片」，找到新项目后长按检查实况效果。",
    })
  } catch (error) {
    await Dialog.alert({ title: "导入失败", message: String(error) })
  } finally {
    Script.exit()
  }
}

void run()
