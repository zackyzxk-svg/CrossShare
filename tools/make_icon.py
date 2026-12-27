"""生成应用图标: icon.icns (macOS)、icon.ico (Windows)、icon.png (Linux), 以及 iOS App 图标。

只在 macOS 上运行 (用 AppKit 绘图, pywebview 已依赖 pyobjc)。生成的文件已提交到仓库,
其他平台构建时直接使用, 无需重新生成。
"""
import os
import struct
import subprocess
import tempfile

import AppKit
from Foundation import NSMakeRect, NSMakePoint

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.normpath(os.path.join(HERE, "..", "resources", "icons"))
IOS_ICON = os.path.normpath(os.path.join(HERE, "..", "ios", "CrossShare", "Assets.xcassets",
                                         "AppIcon.appiconset", "icon-1024.png"))


def draw(size, full_bleed=False):
    """full_bleed: iOS 图标铺满整个方形 (圆角由系统加), 不留边、不透明。"""
    img = AppKit.NSImage.alloc().initWithSize_((size, size))
    img.lockFocus()
    s = size / 1024.0
    # 圆角方形背景 (按 macOS 图标网格留边)
    if full_bleed:
        path = AppKit.NSBezierPath.bezierPathWithRect_(NSMakeRect(0, 0, size, size))
    else:
        rect = NSMakeRect(100 * s, 100 * s, 824 * s, 824 * s)
        path = AppKit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(rect, 185 * s, 185 * s)
    grad = AppKit.NSGradient.alloc().initWithStartingColor_endingColor_(
        AppKit.NSColor.colorWithSRGBRed_green_blue_alpha_(0.16, 0.47, 0.96, 1),
        AppKit.NSColor.colorWithSRGBRed_green_blue_alpha_(0.10, 0.30, 0.78, 1))
    grad.drawInBezierPath_angle_(path, -90)

    # 两个相反方向的箭头, 表示互传
    AppKit.NSColor.whiteColor().set()

    def arrow(y, direction):
        x0, x1 = 270 * s, 754 * s
        shaft = 52 * s
        head_w, head_h = 150 * s, 120 * s
        p = AppKit.NSBezierPath.bezierPath()
        if direction > 0:
            tip, base = x1, x1 - head_w
            p.moveToPoint_(NSMakePoint(x0, y - shaft / 2))
            p.lineToPoint_(NSMakePoint(base, y - shaft / 2))
            p.lineToPoint_(NSMakePoint(base, y - head_h))
            p.lineToPoint_(NSMakePoint(tip, y))
            p.lineToPoint_(NSMakePoint(base, y + head_h))
            p.lineToPoint_(NSMakePoint(base, y + shaft / 2))
            p.lineToPoint_(NSMakePoint(x0, y + shaft / 2))
        else:
            tip, base = x0, x0 + head_w
            p.moveToPoint_(NSMakePoint(x1, y - shaft / 2))
            p.lineToPoint_(NSMakePoint(base, y - shaft / 2))
            p.lineToPoint_(NSMakePoint(base, y - head_h))
            p.lineToPoint_(NSMakePoint(tip, y))
            p.lineToPoint_(NSMakePoint(base, y + head_h))
            p.lineToPoint_(NSMakePoint(base, y + shaft / 2))
            p.lineToPoint_(NSMakePoint(x1, y + shaft / 2))
        p.closePath()
        p.fill()

    arrow(620 * s, +1)
    arrow(404 * s, -1)
    img.unlockFocus()
    return img


def png_bytes(size, full_bleed=False):
    img = draw(size, full_bleed)
    if full_bleed:
        return opaque_png_bytes(img, size)
    rep = AppKit.NSBitmapImageRep.alloc().initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(
        None, size, size, 8, 4, True, False, AppKit.NSDeviceRGBColorSpace, 0, 0)
    rep.setSize_((size, size))
    AppKit.NSGraphicsContext.saveGraphicsState()
    AppKit.NSGraphicsContext.setCurrentContext_(AppKit.NSGraphicsContext.graphicsContextWithBitmapImageRep_(rep))
    img.drawInRect_(NSMakeRect(0, 0, size, size))
    AppKit.NSGraphicsContext.restoreGraphicsState()
    return bytes(rep.representationUsingType_properties_(AppKit.NSBitmapImageFileTypePNG, {}))


def opaque_png_bytes(img, size):
    """iOS 图标不能带透明通道: 画到无 alpha 的 CoreGraphics 位图上再导出 PNG。"""
    import Quartz
    cs = Quartz.CGColorSpaceCreateWithName(Quartz.kCGColorSpaceSRGB)
    ctx = Quartz.CGBitmapContextCreate(None, size, size, 8, 0, cs, Quartz.kCGImageAlphaNoneSkipLast)
    AppKit.NSGraphicsContext.saveGraphicsState()
    AppKit.NSGraphicsContext.setCurrentContext_(
        AppKit.NSGraphicsContext.graphicsContextWithCGContext_flipped_(ctx, False))
    img.drawInRect_(NSMakeRect(0, 0, size, size))
    AppKit.NSGraphicsContext.restoreGraphicsState()
    rep = AppKit.NSBitmapImageRep.alloc().initWithCGImage_(Quartz.CGBitmapContextCreateImage(ctx))
    return bytes(rep.representationUsingType_properties_(AppKit.NSBitmapImageFileTypePNG, {}))


def write_ico(path, sizes):
    """ICO 文件可直接内嵌 PNG (Windows Vista 起支持)。"""
    images = [png_bytes(sz) for sz in sizes]
    header = struct.pack("<HHH", 0, 1, len(images))
    offset = 6 + 16 * len(images)
    entries = b""
    for sz, data in zip(sizes, images):
        entries += struct.pack("<BBBBHHII", sz % 256, sz % 256, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
    with open(path, "wb") as f:
        f.write(header + entries + b"".join(images))


def main():
    with tempfile.TemporaryDirectory() as tmp:
        iconset = os.path.join(tmp, "icon.iconset")
        os.mkdir(iconset)
        for base in (16, 32, 128, 256, 512):
            for scale in (1, 2):
                name = f"icon_{base}x{base}{'@2x' if scale == 2 else ''}.png"
                with open(os.path.join(iconset, name), "wb") as f:
                    f.write(png_bytes(base * scale))
        subprocess.check_call(["iconutil", "-c", "icns", iconset, "-o", os.path.join(OUT, "icon.icns")])
    write_ico(os.path.join(OUT, "icon.ico"), [16, 24, 32, 48, 64, 128, 256])
    with open(os.path.join(OUT, "icon.png"), "wb") as f:
        f.write(png_bytes(512))
    write_ios_icon()
    print("已生成 icon.icns / icon.ico / icon.png 和 iOS 图标")


def write_ios_icon():
    os.makedirs(os.path.dirname(IOS_ICON), exist_ok=True)
    with open(IOS_ICON, "wb") as f:
        f.write(png_bytes(1024, full_bleed=True))


if __name__ == "__main__":
    main()
