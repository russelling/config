"""Buffalo Farm icon: three render-rack slots, each a job progress bar
(green done, blue rendering, amber queued), in the viewer's own palette."""
import io, math, sys
import cairocffi as cairo
from PIL import Image

def hexrgb(h):
    h = h.lstrip("#"); return tuple(int(h[i:i+2], 16) / 255 for i in (0, 2, 4))

def rrect(c, x, y, w, h, r):
    c.new_sub_path()
    c.arc(x + w - r, y + r, r, -math.pi / 2, 0)
    c.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
    c.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
    c.arc(x + r, y + r, r, math.pi, 3 * math.pi / 2)
    c.close_path()

def draw(S):
    surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, S, S)
    c = cairo.Context(surf)
    u = S / 256.0
    # tile
    rrect(c, 8*u, 8*u, 240*u, 240*u, 52*u)
    g = cairo.LinearGradient(0, 8*u, 0, 248*u)
    g.add_color_stop_rgb(0, *hexrgb("#2a2e35"))
    g.add_color_stop_rgb(1, *hexrgb("#15171a"))
    c.set_source(g); c.fill_preserve()
    c.set_source_rgb(*hexrgb("#3a3f47")); c.set_line_width(3*u); c.stroke()

    slots = [("#3fb27f", 1.00), ("#4c8dff", 0.62), ("#d29922", 0.30)]
    x0, w, h, gap = 44*u, 168*u, 40*u, 20*u
    y = (256*u - (3*h + 2*gap)) / 2
    for col, frac in slots:
        # slot
        rrect(c, x0, y, w, h, 10*u)
        c.set_source_rgb(*hexrgb("#0e0f11")); c.fill_preserve()
        c.set_source_rgb(*hexrgb("#33373e")); c.set_line_width(2*u); c.stroke()
        # status LED
        c.arc(x0 + 20*u, y + h/2, 7*u, 0, 2*math.pi)
        c.set_source_rgb(*hexrgb(col)); c.fill()
        # progress track + fill
        tx, tw, th = x0 + 38*u, w - 50*u, 12*u
        ty = y + (h - th) / 2
        rrect(c, tx, ty, tw, th, th/2)
        c.set_source_rgb(*hexrgb("#2c3036")); c.fill()
        rrect(c, tx, ty, max(th, tw*frac), th, th/2)
        c.set_source_rgb(*hexrgb(col)); c.fill()
        y += h + gap
    buf = io.BytesIO(); surf.write_to_png(buf); buf.seek(0)
    return Image.open(buf).convert("RGBA")

out = sys.argv[1]
master = draw(1024)
for s in (256, 64, 32):
    master.resize((s, s), Image.LANCZOS).save("%s/buffalo_farm_%d.png" % (out, s))
master.resize((256, 256), Image.LANCZOS).save(
    "%s/buffalo_farm.ico" % out, sizes=[(16,16),(24,24),(32,32),(48,48),(64,64),(128,128),(256,256)])
# preview sheet on light and dark backgrounds
sheet = Image.new("RGBA", (720, 300), (240, 240, 240, 255))
sheet.paste(Image.new("RGBA", (360, 300), (30, 30, 30, 255)), (360, 0))
for ox in (0, 360):
    im256 = Image.open("%s/buffalo_farm_256.png" % out)
    sheet.alpha_composite(im256, (ox + 10, 22))
    sheet.alpha_composite(Image.open("%s/buffalo_farm_64.png" % out), (ox + 280, 40))
    sheet.alpha_composite(Image.open("%s/buffalo_farm_32.png" % out), (ox + 296, 130))
    sheet.alpha_composite(master.resize((16, 16), Image.LANCZOS), (ox + 304, 190))
sheet.save("%s/preview.png" % out)
