import sys, glob, os
from PIL import Image
src, dst = sys.argv[1], sys.argv[2]
os.makedirs(dst, exist_ok=True)
for f in glob.glob(src + '/*.tga'):
    n = os.path.basename(f)[:-4]
    if n.endswith('_specular') or n.endswith('_normal'):
        continue
    im = Image.open(f).transpose(Image.FLIP_TOP_BOTTOM)  # FBX UVs assume flipY=true; glTF uses flipY=false
    if 'opacity' in n:
        im.convert('RGBA').resize((512, 512), Image.LANCZOS).save(f'{dst}/{n}.png', optimize=True)
    else:
        im.convert('RGB').resize((1024, 1024), Image.LANCZOS).save(f'{dst}/{n}.jpg', quality=84, optimize=True)
