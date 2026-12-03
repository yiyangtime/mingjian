/** 页头头像：本地上传裁成 128×128 JPEG；AI 方案也在本地绘制，避免模型输出绕过校验。 */
const MAX_INPUT = 5 * 1024 * 1024
const SIDE = 128

const PATTERNS = ['dots', 'rings', 'waves', 'none'] as const
export type AvatarPattern = typeof PATTERNS[number]
export interface AvatarSpec {
  bg: [string, string]
  fg: string
  glyph: string
  pattern: AvatarPattern
}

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

function isHex(v: unknown): v is string {
  return typeof v === 'string' && /^#[0-9a-f]{6}$/i.test(v)
}

export function isAvatarSpec(value: unknown): value is AvatarSpec {
  const s = value as AvatarSpec | null
  return !!s && typeof s === 'object'
    && Array.isArray(s.bg) && s.bg.length === 2 && s.bg.every(isHex)
    && isHex(s.fg)
    && typeof s.glyph === 'string' && s.glyph.length > 0 && s.glyph.length <= 8
    && PATTERNS.includes(s.pattern)
}

function drawPattern(ctx: CanvasRenderingContext2D, pattern: AvatarPattern,
  fg: string, side: number): void {
  if (pattern === 'none') return
  ctx.save()
  ctx.globalAlpha = 0.16
  ctx.strokeStyle = fg
  ctx.fillStyle = fg
  if (pattern === 'dots') {
    const step = side / 7
    for (let y = step / 2; y < side; y += step) {
      for (let x = step / 2; x < side; x += step) {
        ctx.beginPath()
        ctx.arc(x, y, side * 0.018, 0, Math.PI * 2)
        ctx.fill()
      }
    }
  } else if (pattern === 'rings') {
    ctx.lineWidth = Math.max(1, side * 0.018)
    for (let r = side * 0.16; r < side * 0.72; r += side * 0.18) {
      ctx.beginPath()
      ctx.arc(side / 2, side / 2, r, 0, Math.PI * 2)
      ctx.stroke()
    }
  } else {
    ctx.lineWidth = Math.max(1, side * 0.022)
    for (let i = 0; i < 3; i++) {
      ctx.beginPath()
      for (let x = 0; x <= side; x += 4) {
        const y = side * (0.3 + i * 0.2) + Math.sin((x / side) * Math.PI * 2 + i) * side * 0.055
        if (x === 0) ctx.moveTo(x, y)
        else ctx.lineTo(x, y)
      }
      ctx.stroke()
    }
  }
  ctx.restore()
}

/** 把模型给出的方案绘成 128×128 JPEG；非法规格直接拒绝，不把脏数据传到服务端。 */
export function renderAvatarSpec(spec: AvatarSpec, side: number = SIDE): string {
  if (!isAvatarSpec(spec)) throw new Error('头像方案不合法')
  const canvas = document.createElement('canvas')
  canvas.width = canvas.height = side
  const ctx = canvas.getContext('2d')
  if (!ctx) throw new Error('当前浏览器不支持图片处理')
  const bg = ctx.createLinearGradient(0, 0, side, side)
  bg.addColorStop(0, spec.bg[0])
  bg.addColorStop(1, spec.bg[1])
  ctx.fillStyle = bg
  ctx.fillRect(0, 0, side, side)
  drawPattern(ctx, spec.pattern, spec.fg, side)
  ctx.fillStyle = spec.fg
  ctx.textAlign = 'center'
  ctx.textBaseline = 'middle'
  ctx.font = `600 ${Math.round(side * 0.5)}px "Segoe UI Emoji", "Apple Color Emoji", `
    + '"Noto Color Emoji", system-ui, sans-serif'
  ctx.fillText(spec.glyph, side / 2, side * 0.54)
  return canvas.toDataURL('image/jpeg', 0.9)
}
