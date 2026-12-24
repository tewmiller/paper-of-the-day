from PIL import Image, ImageDraw, ImageFont
W = 1400
img = Image.new("RGB", (W, W), (12, 27, 51))
d = ImageDraw.Draw(img)
# soft vertical gradient
for y in range(W):
    t = y / W
    d.line([(0, y), (W, y)], fill=(int(12 + 10 * t), int(27 + 18 * t), int(51 + 30 * t)))
# ECG trace across the middle
teal = (64, 214, 196)
base = 960
pts, x = [], 0
beat = [(0, 0), (40, 0), (55, -18), (70, 0), (95, 0), (105, 30), (125, -200), (145, 70), (160, 0), (210, 0), (240, -40), (275, 0), (330, 0)]
while x < W:
    for bx, by in beat:
        pts.append((x + bx, base + by))
    x += 330
d.line([p for p in pts if p[0] <= W + 40], fill=teal, width=12, joint="curve")
bold = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
reg = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
def center(text, y, font, fill):
    w = d.textlength(text, font=font)
    d.text(((W - w) / 2, y), text, font=font, fill=fill)
center("CRITICAL CARE", 200, ImageFont.truetype(bold, 64), teal)
center("Paper of", 300, ImageFont.truetype(bold, 190), (255, 255, 255))
center("the Day", 500, ImageFont.truetype(bold, 190), (255, 255, 255))
center("read aloud, in full", 1150, ImageFont.truetype(reg, 80), (205, 220, 235))
img.save("cover.jpg", quality=90)
img.resize((350, 350)).save("cover_small.png")
