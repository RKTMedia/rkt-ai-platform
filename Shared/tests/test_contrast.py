import unittest
from rkt_qt.theme import ACCENTS,palette


def luminance(color):
    rgb=[int(color[i:i+2],16)/255 for i in (1,3,5)]
    linear=[v/12.92 if v<=.04045 else ((v+.055)/1.055)**2.4 for v in rgb]
    return sum(a*b for a,b in zip(linear,(.2126,.7152,.0722)))


def contrast(a,b):
    low,high=sorted((luminance(a),luminance(b)))
    return (high+.05)/(low+.05)


def measure(factory):
    for theme in ('Dark','Light'):
        for accent in ACCENTS:
            p=factory(theme,accent)
            for foreground in ('text','muted','faint','success','danger','warn','accent'):
                for background in ('window','side','surface','raised','hover','selected','code'):
                    yield theme,accent,foreground,background,contrast(p[foreground],p[background])
            yield theme,accent,'onaccent','accent',contrast(p['onaccent'],p['accent'])


class ThemeTests(unittest.TestCase):
    def test_text_contrast(self):
        for theme,accent,fg,bg,value in measure(palette):
            with self.subTest(theme=theme,accent=accent,fg=fg,bg=bg):
                self.assertGreaterEqual(value,4.5)

    def test_interactive_states(self):
        for theme in ('Dark','Light'):
            for accent in ACCENTS:
                p=palette(theme,accent)
                self.assertEqual(len({p[k] for k in ('accent','accent_hover','accent_pressed')}),3)
                for state in ('accent','accent_hover','accent_pressed'):
                    self.assertGreaterEqual(contrast(p[state],p['onaccent']),4.5)
                for state in ('window','side','surface','selected','raised','hover','accent_soft'):
                    self.assertGreaterEqual(contrast(p[state],p['focus']),3)
                    self.assertGreaterEqual(contrast(p[state],p['text']),4.5)
