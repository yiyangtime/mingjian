/** 页头头像：本地裁成 128×128 JPEG data URL，避免原图直传把库撑大。 */
const MAX_INPUT = 5 * 1024 * 1024
const SIDE = 128

function loadImage(url: string): Promise<HTMLImageElement> {
  return new Promise((resolve, reject) => {
    const img = new Image()
    img.onload = () => resolve(img)
    img.onerror = () => reject(new Error('图片解析失败，请换一张'))
    img.src = url
  })
}

export async function fileToAvatar(file: File): Promise<string> {
  if (!['image/png', 'image/jpeg', 'image/webp'].includes(file.type)) {
    throw new Error('请选择 PNG / JPEG / WebP 图片')
  }
  if (file.size > MAX_INPUT) throw new Error('图片不能超过 5 MB')
  const url = URL.createObjectURL(file)
  try {
    const img = await loadImage(url)
    const side = Math.min(img.width, img.height)
    if (!side) throw new Error('图片尺寸无效')
    const sx = (img.width - side) / 2
    const sy = (img.height - side) / 2
    const canvas = document.createElement('canvas')
    canvas.width = SIDE
    canvas.height = SIDE
    const ctx = canvas.getContext('2d')
    if (!ctx) throw new Error('当前浏览器不支持图片处理')
    // 先铺白底：透明 PNG 转 JPEG 时不会变成黑块
    ctx.fillStyle = '#fff'
    ctx.fillRect(0, 0, SIDE, SIDE)
    ctx.drawImage(img, sx, sy, side, side, 0, 0, SIDE, SIDE)
    return canvas.toDataURL('image/jpeg', 0.86)
  } finally {
    URL.revokeObjectURL(url)
  }
}