"""Export presentations as real .pptx files in one of five slide themes.

Each theme draws its own shapes (bands, frames, circles, triangles), typography and
colours, and has designs for eight slide types: title, content, multiple choice,
rating scale, quiz, word cloud, results chart and thank-you. Questions are rendered
with their live results. python-pptx is imported lazily so the rest of the app works
without it.

Public API:
    build_pptx(presentation, theme=None) -> bytes   a presentation with its real results
    build_sample_pptx(theme)             -> bytes   the eight designs with sample content
"""
import re
import io

from . import services
from .models import DEFAULT_THEME, Slide, normalize_theme

TYPE_LABELS = dict(Slide.ALL_TYPE_CHOICES)
GREEN = "#16A34A"
RED = "#DC2626"

# --------------------------------------------------------------------------- theme tokens
THEMES = {
    "modern_minimal": {
        "font": "Segoe UI", "title_font": "Segoe UI", "bg": "#FFFFFF", "fg": "#14213D", "muted": "#5B6B85",
        "accent": "#FFB020", "panel": "#F6F8FB", "panel_line": "#E2E8F0", "on_accent": "#14213D",
        "bars": ["#14213D", "#FFB020", "#3B5B92", "#F59E0B", "#64748B", "#0EA5A4"],
        "dark_bg": "#14213D", "title_color": "#14213D", "title_align": "left",
    },
    "creative_gradient": {
        "font": "Trebuchet MS", "title_font": "Trebuchet MS", "bg": "#2D3CC4", "fg": "#FFFFFF", "muted": "#E9D5FF",
        "accent": "#FDE68A", "panel": "#FFFFFF", "panel_alpha": 18, "panel_line": "#FFFFFF", "on_accent": "#4C1D95",
        "bars": ["#FDE68A", "#F9A8D4", "#A5F3FC", "#C4B5FD", "#FFFFFF", "#86EFAC"],
        "title_color": "#FFFFFF", "title_align": "left", "grad": ("#5B21B6", "#2563EB", "#DB2777"),
    },
    "elegant_light": {
        "font": "Georgia", "title_font": "Georgia", "bg": "#F6EFE5", "fg": "#2B2320", "muted": "#7B6A5C",
        "accent": "#8A5A3B", "panel": "#FBF7F1", "panel_line": "#DCCDB8", "on_accent": "#F6EFE5",
        "bars": ["#2B2320", "#A67C52", "#C8B79F", "#7A5C45", "#5C4A3D", "#B89B72"],
        "title_color": "#2B2320", "title_align": "center",
    },
    "corporate_professional": {
        "font": "Segoe UI", "title_font": "Segoe UI", "bg": "#FFFFFF", "fg": "#0F2742", "muted": "#546E8A",
        "accent": "#38BDF8", "panel": "#F3F8FD", "panel_line": "#CFE1F3", "on_accent": "#FFFFFF",
        "bars": ["#0B5CAD", "#38BDF8", "#1E3A8A", "#60A5FA", "#0E7490", "#93C5FD"],
        "title_color": "#FFFFFF", "title_align": "left", "blue": "#0B5CAD",
    },
    "dark_executive": {
        "font": "Georgia", "title_font": "Georgia", "bg": "#0B0B0F", "fg": "#F5F1E6", "muted": "#A59F8E",
        "accent": "#D4AF37", "panel": "#1A1A21", "panel_line": "#5A4A1A", "on_accent": "#121218",
        "bars": ["#D4AF37", "#F3E5AB", "#B8962E", "#8A6F1E", "#E8D48B", "#9C9C9C"],
        "title_color": "#F5F1E6", "title_align": "left",
    },
}


def _sample_specs():
    """The eight designs with sample content (also what the theme previews show)."""
    return [
        {"kind": "title", "title": "Innovation for a Better Future", "subtitle": "Live session · AgenticX Voice",
         "code": "4821 7390"},
        {"kind": "content", "kicker": "Agenda", "title": "What we will cover today",
         "bullets": ["Wins and key numbers", "Roadmap for next quarter", "Open questions from the room"]},
        {"kind": "mc", "kicker": "Question 2 of 6", "title": "Which feature do you like most?", "total": 128,
         "options": [{"text": "Ease of use", "count": 54}, {"text": "Real-time results", "count": 45},
                     {"text": "Beautiful themes", "count": 29}]},
        {"kind": "scale", "kicker": "Rating", "title": "How was this session?", "total": 96, "average": 4.3,
         "counts": [("1", 2), ("2", 4), ("3", 12), ("4", 38), ("5", 40)], "min_label": "Not great",
         "max_label": "Excellent"},
        {"kind": "quiz", "kicker": "Quiz · 100 pts", "title": "What is the capital of France?", "total": 80,
         "options": [{"text": "Paris", "count": 66, "correct": True}, {"text": "Rome", "count": 9},
                     {"text": "Madrid", "count": 5}]},
        {"kind": "cloud", "kicker": "Word cloud", "title": "One word for today?", "total": 40,
         "words": [("Inspiring", 12), ("clear", 8), ("fast", 5), ("fun", 3), ("Useful", 10), ("smart", 4), ("bold", 6)]},
        {"kind": "results", "kicker": "Live results · 128 answers", "title": "How do you commute?", "total": 128,
         "options": [{"text": "Train", "count": 44}, {"text": "Bike", "count": 31}, {"text": "Car", "count": 26},
                     {"text": "Walk", "count": 17}, {"text": "Bus", "count": 10}]},
        {"kind": "thanks", "kicker": "That is a wrap", "title": "Thank you!",
         "subtitle": "Questions? Follow up with your presenter."},
    ]


# --------------------------------------------------------------------------- spec building
def _specs_for(presentation):
    """Turn a presentation + its live results into neutral slide specs."""
    count = presentation.slides.count()
    code = presentation.display_code
    specs = [{"kind": "title", "title": presentation.title,
              "subtitle": f"{count} question{'s' if count != 1 else ''}", "code": code}]
    for number, slide in enumerate(presentation.slides.all().prefetch_related("options"), start=1):
        results = services.results_data(slide)
        kicker = f"Question {number} of {count} · {TYPE_LABELS.get(slide.type, slide.type)}"
        base = {"kicker": kicker, "title": slide.question, "total": results.get("total", 0),
                "notes": slide.ai_summary or ""}
        options = list(slide.options.all())
        kind = results["kind"]
        if kind == "options":
            opts = [{"text": o.text, "count": results["counts"].get(str(o.id), 0),
                     "correct": bool(slide.type == Slide.QUIZ and o.is_correct)} for o in options]
            specs.append({**base, "kind": "quiz" if slide.type == Slide.QUIZ else "mc", "options": opts})
        elif kind == "ranking":
            ordered = sorted(options, key=lambda o: -results["scores"].get(str(o.id), 0))
            specs.append({**base, "kind": "results", "kicker": kicker + " · Borda score",
                          "options": [{"text": o.text, "count": results["scores"].get(str(o.id), 0)} for o in ordered]})
        elif kind == "allocation":
            ordered = sorted(options, key=lambda o: -results["averages"].get(str(o.id), 0))
            specs.append({**base, "kind": "results", "kicker": kicker + " · average points of 100",
                          "options": [{"text": o.text, "count": results["averages"].get(str(o.id), 0)} for o in ordered]})
        elif kind == "scale":
            specs.append({**base, "kind": "scale", "average": results.get("average"),
                          "counts": [(k, v) for k, v in results["counts"].items()],
                          "min_label": slide.scale_min_label, "max_label": slide.scale_max_label})
        elif kind == "words":
            specs.append({**base, "kind": "cloud", "words": [(w["word"], w["count"]) for w in results["words"][:24]]})
        elif kind == "content":
            specs.append({**base, "kind": "content", "kicker": kicker, "bullets": results["bullets"] or [""]})
        elif kind == "qa":
            items = [f"{q['text']}  (▲ {q['upvotes']})" for q in results["questions"][:8]]
            specs.append({**base, "kind": "content", "bullets": items or ["No questions yet."]})
        elif kind == "entries":
            items = [e["text"] for e in results["entries"][:8]]
            specs.append({**base, "kind": "content", "bullets": items or ["No answers yet."]})
        elif kind == "pins":
            specs.append({**base, "kind": "content", "bullets": [f"{results['total']} pins placed on the image"]})
        else:
            specs.append({**base, "kind": "content", "bullets": ["(no results)"]})
    specs.append({"kind": "thanks", "kicker": "That is a wrap", "title": "Thank you!",
                  "subtitle": f"{presentation.title}"})
    return specs


# --------------------------------------------------------------------------- rendering
def _render(theme_key, specs, code="", brand=None):
    from lxml import etree
    from pptx import Presentation as Deck
    from pptx.chart.data import CategoryChartData
    from pptx.dml.color import RGBColor
    from pptx.enum.chart import XL_CHART_TYPE, XL_LABEL_POSITION
    from pptx.enum.shapes import MSO_SHAPE
    from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
    from pptx.util import Emu, Inches, Pt

    T = THEMES[theme_key]
    if brand:
        T = dict(T, accent=brand, bars=[brand] + list(T["bars"][1:]))
    deck = Deck()
    deck.slide_width = Inches(13.333)
    deck.slide_height = Inches(7.5)
    W, H = 13.333, 7.5
    blank = deck.slide_layouts[6]

    def rgb(c):
        c = c.lstrip("#")
        if len(c) == 3:
            c = "".join(ch * 2 for ch in c)
        return RGBColor(int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16))

    def alpha(shape_fill_color_parent, pct):
        """Set transparency (pct = opacity %) on a solid fill."""
        srgb = shape_fill_color_parent._element.xpath(".//a:solidFill/a:srgbClr")
        if srgb:
            node = etree.SubElement(srgb[0], "{http://schemas.openxmlformats.org/drawingml/2006/main}alpha")
            node.set("val", str(int(pct * 1000)))

    def shape(slide, kind, x, y, w, h, fill=None, line=None, line_w=1.0, opacity=None, radius=None):
        shp = slide.shapes.add_shape(kind, Inches(x), Inches(y), Inches(w), Inches(h))
        if fill:
            shp.fill.solid()
            shp.fill.fore_color.rgb = rgb(fill)
            if opacity is not None:
                alpha(shp, opacity)
        else:
            shp.fill.background()
        if line:
            shp.line.color.rgb = rgb(line)
            shp.line.width = Pt(line_w)
        else:
            shp.line.fill.background()
        shp.shadow.inherit = False
        if radius is not None and kind == MSO_SHAPE.ROUNDED_RECTANGLE:
            shp.adjustments[0] = radius
        return shp

    def rect(slide, *a, **k):
        return shape(slide, MSO_SHAPE.RECTANGLE, *a, **k)

    def rrect(slide, *a, radius=0.18, **k):
        return shape(slide, MSO_SHAPE.ROUNDED_RECTANGLE, *a, radius=radius, **k)

    def oval(slide, *a, **k):
        return shape(slide, MSO_SHAPE.OVAL, *a, **k)

    def text(slide, value, x, y, w, h, size=18, color=None, bold=False, font=None, align="left",
             anchor="top", italic=False, caps=False):
        box = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
        frame = box.text_frame
        frame.word_wrap = True
        frame.margin_left = frame.margin_right = Inches(0.04)
        frame.margin_top = frame.margin_bottom = Inches(0.02)
        frame.vertical_anchor = {"top": MSO_ANCHOR.TOP, "middle": MSO_ANCHOR.MIDDLE, "bottom": MSO_ANCHOR.BOTTOM}[anchor]
        para = frame.paragraphs[0]
        para.alignment = {"left": PP_ALIGN.LEFT, "center": PP_ALIGN.CENTER, "right": PP_ALIGN.RIGHT}[align]
        run = para.add_run()
        run.text = str(value).upper() if caps else str(value)
        run.font.size = Pt(size)
        run.font.bold = bold
        run.font.italic = italic
        run.font.name = font or T["font"]
        run.font.color.rgb = rgb(color or T["fg"])
        return box

    ok_green = "#86EFAC" if theme_key in ("creative_gradient", "dark_executive") else GREEN

    def fit(title, big=38):
        n = len(title)
        return big if n <= 44 else big - 6 if n <= 80 else big - 12

    # ---- backgrounds & decoration ------------------------------------------------
    def background(slide, dark=False):
        bgc = T.get("dark_bg") if dark and T.get("dark_bg") else T["bg"]
        fill = slide.background.fill
        fill.solid()
        fill.fore_color.rgb = rgb(bgc)
        if theme_key == "creative_gradient":
            g = rect(slide, 0, 0, W, H, fill=T["grad"][1])
            g.fill.gradient()
            g.fill.gradient_angle = 35
            stops = g.fill.gradient_stops
            stops[0].color.rgb = rgb(T["grad"][0])
            stops[0].position = 0
            stops[1].color.rgb = rgb(T["grad"][2])
            stops[1].position = 1
            oval(slide, 8.6, -2.2, 6.4, 6.4, fill="#FFFFFF", opacity=16)
            oval(slide, -2.0, 4.6, 5.2, 5.2, fill="#A5F3FC", opacity=20)
        elif theme_key == "elegant_light":
            rect(slide, 0.28, 0.28, W - 0.56, H - 0.56, line="#C9B79E", line_w=1.25)
            rect(slide, 0.42, 0.42, W - 0.84, H - 0.84, line="#DCCDB8", line_w=0.75)
        elif theme_key == "dark_executive":
            rect(slide, 0.3, 0.3, W - 0.6, H - 0.6, line="#D4AF37", line_w=1.25)
            rect(slide, 0.62, 0.55, 1.1, 0.06, fill="#D4AF37")
        elif theme_key == "modern_minimal":
            if dark:
                rect(slide, 0, 0, 0.55, H, fill="#FFB020")
            else:
                rect(slide, 0, 0, W, 0.32, fill="#14213D")
                rect(slide, 0, 0.32, 0.22, H - 0.32, fill="#FFB020")
        elif theme_key == "corporate_professional":
            tri = shape(slide, MSO_SHAPE.RIGHT_TRIANGLE, W - 2.3, H - 2.3, 2.3, 2.3, fill="#0B5CAD")
            # right triangle sits bottom-left by default: mirror it to the bottom-right corner
            tri._element.spPr.xfrm.set("flipH", "1")
            tri2 = shape(slide, MSO_SHAPE.RIGHT_TRIANGLE, W - 1.15, H - 1.15, 1.15, 1.15, fill="#38BDF8")
            tri2._element.spPr.xfrm.set("flipH", "1")

    def header(slide, kicker, title, size=34):
        """Kicker + title, laid out per theme. Returns the y where the body can start."""
        tk = theme_key
        title = str(title)
        if tk == "corporate_professional":
            rect(slide, 0, 0, W, 1.75, fill="#0B5CAD")
            rect(slide, 0, 1.75, W, 0.07, fill="#38BDF8")
            if kicker:
                text(slide, kicker, 0.7, 0.2, W - 1.4, 0.35, 12, "#BFE3FF", True, caps=True)
            text(slide, title, 0.7, 0.55, W - 1.4, 1.1, fit(title, size), "#FFFFFF", True, anchor="middle")
            return 2.15
        if tk == "elegant_light":
            if kicker:
                text(slide, kicker, 0.9, 0.85, W - 1.8, 0.35, 12, "#8A5A3B", True, align="center", caps=True)
            text(slide, title, 0.9, 1.2, W - 1.8, 1.0, fit(title, size), T["fg"], True, align="center", anchor="middle")
            rect(slide, W / 2 - 1.3, 2.3, 1.0, 0.012, fill="#A67C52")
            rect(slide, W / 2 + 0.3, 2.3, 1.0, 0.012, fill="#A67C52")
            text(slide, "❦", W / 2 - 0.25, 2.12, 0.5, 0.4, 14, "#A67C52", align="center")
            return 2.75
        if tk == "dark_executive":
            if kicker:
                text(slide, kicker, 0.62, 0.8, W - 1.4, 0.35, 12, "#D4AF37", True, caps=True)
            text(slide, title, 0.62, 1.15, W - 1.4, 1.1, fit(title, size), T["fg"], True, anchor="middle")
            return 2.45
        if tk == "creative_gradient":
            if kicker:
                text(slide, kicker, 0.8, 0.55, W - 1.6, 0.35, 12, "#FDE68A", True, caps=True)
            text(slide, title, 0.8, 0.9, W - 1.6, 1.2, fit(title, size + 2), "#FFFFFF", True, anchor="middle")
            return 2.3
        # modern business
        if kicker:
            text(slide, kicker, 0.85, 0.6, W - 1.7, 0.35, 12, "#B7791F", True, caps=True)
        text(slide, title, 0.85, 0.95, W - 1.7, 1.1, fit(title, size), T["fg"], True, anchor="middle")
        rect(slide, 0.9, 2.08, 1.1, 0.07, fill="#FFB020")
        return 2.45

    def footer(slide, left="", right=""):
        color = T["muted"]
        if theme_key == "creative_gradient":
            color = "#E9D5FF"
        x0 = 0.85 if theme_key not in ("elegant_light", "dark_executive") else 0.75
        text(slide, left or "AgenticX Voice", x0, H - 0.62, 5, 0.3, 11, color)
        if right:
            text(slide, right, W - 5.8, H - 0.62, 4.5 if theme_key != "corporate_professional" else 3.4, 0.3, 11,
                 color, align="right")

    def panel(slide, x, y, w, h):
        kw = {"fill": T["panel"], "line": T.get("panel_line")}
        if T.get("panel_alpha"):
            kw["opacity"] = T["panel_alpha"]
            kw["line"] = "#FFFFFF"
        return rrect(slide, x, y, w, h, radius=0.06, line_w=0.75, **kw)

    body_x = lambda: 0.85 if theme_key not in ("elegant_light", "dark_executive") else 0.9

    # ---- slide kinds --------------------------------------------------------------
    def s_title(spec):
        s = deck.slides.add_slide(blank)
        dark_title = theme_key == "modern_minimal"
        background(s, dark=dark_title)
        title = spec["title"]
        tk = theme_key
        if tk == "modern_minimal":
            rect(s, 0.55, 0, W - 0.55, H, fill="#14213D")
            rect(s, 1.2, 3.55, 1.6, 0.09, fill="#FFB020")
            text(s, spec.get("subtitle", ""), 1.2, 1.9, 9, 0.4, 14, "#FFB020", True, caps=True)
            text(s, title, 1.2, 2.3, 10.5, 1.2, fit(title, 48), "#FFFFFF", True, anchor="bottom")
            if spec.get("code"):
                rrect(s, 1.2, 4.1, 3.6, 0.6, fill="#FFB020", radius=0.5)
                text(s, f"Join  {spec['code']}", 1.2, 4.1, 3.6, 0.6, 18, "#14213D", True, align="center", anchor="middle")
        elif tk == "creative_gradient":
            text(s, spec.get("subtitle", ""), 1.0, 2.0, W - 2, 0.4, 14, "#FDE68A", True, caps=True)
            text(s, title, 1.0, 2.45, W - 2.6, 1.8, fit(title, 54), "#FFFFFF", True, anchor="middle")
            if spec.get("code"):
                rrect(s, 1.0, 4.55, 3.8, 0.62, fill="#FDE68A", radius=0.5)
                text(s, f"Join  {spec['code']}", 1.0, 4.55, 3.8, 0.62, 18, "#4C1D95", True, align="center", anchor="middle")
        elif tk == "elegant_light":
            text(s, spec.get("subtitle", ""), 1.0, 1.9, W - 2, 0.4, 13, "#8A5A3B", True, align="center", caps=True)
            text(s, title, 1.2, 2.4, W - 2.4, 1.7, fit(title, 50), T["fg"], True, align="center", anchor="middle")
            rect(s, W / 2 - 1.5, 4.35, 1.2, 0.012, fill="#A67C52")
            rect(s, W / 2 + 0.3, 4.35, 1.2, 0.012, fill="#A67C52")
            text(s, "❦", W / 2 - 0.25, 4.17, 0.5, 0.4, 16, "#A67C52", align="center")
            if spec.get("code"):
                text(s, f"Join code  {spec['code']}", 1.0, 4.75, W - 2, 0.5, 18, T["muted"], align="center", italic=True)
        elif tk == "corporate_professional":
            rect(s, 0, 1.9, W, 2.6, fill="#0B5CAD")
            rect(s, 0, 4.5, W, 0.09, fill="#38BDF8")
            text(s, spec.get("subtitle", ""), 0.9, 1.55, 9, 0.35, 13, "#0B5CAD", True, caps=True)
            text(s, title, 0.9, 2.0, W - 3.2, 2.4, fit(title, 48), "#FFFFFF", True, anchor="middle")
            if spec.get("code"):
                text(s, f"Join code  {spec['code']}", 0.9, 4.85, 7, 0.5, 18, "#0B5CAD", True)
        else:  # dark executive
            text(s, spec.get("subtitle", ""), 0.95, 2.0, W - 2, 0.4, 13, "#D4AF37", True, caps=True)
            text(s, title, 0.95, 2.45, W - 2.2, 1.9, fit(title, 52), T["fg"], True, anchor="middle")
            rect(s, 0.98, 4.5, 1.4, 0.05, fill="#D4AF37")
            if spec.get("code"):
                text(s, f"Join code  {spec['code']}", 0.95, 4.8, 8, 0.5, 18, "#D4AF37")
        return s

    def new_slide(spec):
        s = deck.slides.add_slide(blank)
        background(s)
        top = header(s, spec.get("kicker", ""), spec["title"])
        if spec.get("notes"):
            s.notes_slide.notes_text_frame.text = spec["notes"]
        return s, top

    def s_content(spec):
        s, top = new_slide(spec)
        bullets = spec.get("bullets") or [""]
        n = min(len(bullets), 7)
        step = min(0.78, (H - top - 1.2) / max(n, 1))
        x = body_x()
        centered = theme_key == "elegant_light"
        for i, item in enumerate(bullets[:7]):
            y = top + 0.1 + i * step
            dot = T["accent"] if theme_key != "corporate_professional" else "#0B5CAD"
            if centered:
                text(s, item, 1.5, y, W - 3, step, 21, T["fg"], align="center", anchor="middle")
            else:
                oval(s, x + 0.02, y + step / 2 - 0.09, 0.18, 0.18, fill=dot)
                text(s, item, x + 0.4, y, W - 2 * x - 0.5, step, 22, T["fg"], anchor="middle")
        footer(s, right="")
        return s

    def bar_rows(s, top, options, quiz=False, total=0):
        """Option rows with proportional bars (shapes), used by multiple choice and quiz."""
        opts = options[:8]
        n = max(len(opts), 1)
        avail = H - top - 1.0
        row_h = min(0.95, avail / n)
        x = body_x()
        w = W - 2 * x - (1.0 if theme_key != "corporate_professional" else 2.0)
        mx = max([o["count"] for o in opts] + [1])
        tot = total or sum(o["count"] for o in opts) or 1
        for i, o in enumerate(opts):
            y = top + i * row_h
            correct = quiz and o.get("correct")
            dim = quiz and not o.get("correct")
            panel(s, x, y, w, row_h - 0.14)
            color = ok_green if correct else T["bars"][i % len(T["bars"])]
            if dim:
                color = T["panel_line"] if theme_key != "creative_gradient" else "#E9D5FF"
            frac = o["count"] / mx
            bar_w = max(0.06, (w - 0.3) * frac)
            rrect(s, x + 0.15, y + row_h - 0.14 - 0.2, bar_w, 0.1, fill=color, radius=0.5)
            label = o["text"] + ("   ✓ Correct" if correct else "")
            text(s, label, x + 0.2, y + 0.03, w * 0.72, row_h - 0.42, 18, ok_green if correct else T["fg"],
                 bool(correct), anchor="middle")
            pct = round(o["count"] / tot * 100)
            text(s, f"{pct}%  ·  {o['count']}", x + w - 2.3, y + 0.03, 2.1, row_h - 0.42, 16, T["muted"] if theme_key != "creative_gradient"
                 else "#FFFFFF", True, align="right", anchor="middle")

    def s_mc(spec):
        s, top = new_slide(spec)
        bar_rows(s, top, spec["options"], total=spec.get("total", 0))
        footer(s, right=f"{spec.get('total', 0)} responses")
        return s

    def s_quiz(spec):
        s, top = new_slide(spec)
        bar_rows(s, top, spec["options"], quiz=True, total=spec.get("total", 0))
        total = spec.get("total", 0) or sum(o["count"] for o in spec["options"])
        right = sum(o["count"] for o in spec["options"] if o.get("correct"))
        note = f"{round(right / total * 100)}% answered correctly" if total else "No answers yet"
        footer(s, right=note)
        return s

    def s_scale(spec):
        s, top = new_slide(spec)
        counts = spec["counts"]
        n = max(len(counts), 1)
        mx = max([c for _, c in counts] + [1])
        x0 = body_x() + 0.3
        area_w = W - 2 * x0 - (3.0 if theme_key != "corporate_professional" else 3.4)
        gap = area_w / n
        base_y = H - 2.0
        max_h = max(1.2, base_y - top - 0.4)
        for i, (label, c) in enumerate(counts):
            cx = x0 + gap * i + gap / 2
            h = max(0.08, max_h * 0.82 * c / mx)
            rrect(s, cx - 0.32, base_y - h - 0.7, 0.64, h, fill=T["bars"][i % len(T["bars"])], radius=0.3)
            text(s, str(c), cx - 0.5, base_y - h - 1.05, 1.0, 0.32, 13, T["muted"] if theme_key != "creative_gradient" else "#fff",
                 True, align="center")
            o = oval(s, cx - 0.33, base_y - 0.62, 0.66, 0.66, fill=T["panel"], opacity=T.get("panel_alpha"),
                     line=T["accent"] if theme_key != "corporate_professional" else "#0B5CAD", line_w=1.5)
            text(s, str(label), cx - 0.33, base_y - 0.62, 0.66, 0.66, 18, T["fg"], True, align="center", anchor="middle")
        if spec.get("min_label"):
            text(s, spec["min_label"], x0, base_y + 0.12, 3, 0.3, 12, T["muted"] if theme_key != "creative_gradient" else "#fff")
        if spec.get("max_label"):
            text(s, spec["max_label"], x0 + area_w - 3, base_y + 0.12, 3, 0.3, 12,
                 T["muted"] if theme_key != "creative_gradient" else "#fff", align="right")
        if spec.get("average") is not None:
            cx = W - x0 - (1.4 if theme_key != "corporate_professional" else 2.2)
            c = oval(s, cx - 1.2, top + 0.4, 2.4, 2.4, fill=T["accent"] if theme_key != "corporate_professional" else "#0B5CAD")
            text(s, str(spec["average"]), cx - 1.2, top + 0.75, 2.4, 1.1, 44, T["on_accent"], True, align="center", anchor="middle")
            text(s, "average", cx - 1.2, top + 1.85, 2.4, 0.4, 14, T["on_accent"], align="center")
        footer(s, right=f"{spec.get('total', 0)} responses")
        return s

    def s_cloud(spec):
        s, top = new_slide(spec)
        words = spec.get("words") or []
        x0, x1 = body_x() + 0.2, W - body_x() - 0.2 - (1.6 if theme_key == "corporate_professional" else 0)
        y = top + 0.2
        if not words:
            text(s, "Waiting for answers…", x0, y + 1, x1 - x0, 0.6, 22, T["muted"], align="center")
        else:
            mx = max(c for _, c in words)
            ordered = sorted(words, key=lambda wc: -wc[1])
            rows, cur, cur_w = [], [], 0.0
            items = []
            for idx, (word, c) in enumerate(ordered):
                size = int(20 + 38 * c / mx)
                items.append((word, size, T["bars"][idx % len(T["bars"])], len(word) * size * 0.56 / 72 + 0.35))
            # centre-out ordering reads more like a cloud
            items = items[0::2][::-1] + items[1::2]
            for it in items:
                if cur and cur_w + it[3] > x1 - x0:
                    rows.append(cur)
                    cur, cur_w = [], 0.0
                cur.append(it)
                cur_w += it[3]
            rows.append(cur)
            heights = [max(it[1] for it in r) / 72 * 1.25 for r in rows]
            total_h = sum(heights)
            y = top + max(0.1, (H - top - 1.0 - total_h) / 2)
            for r, rh in zip(rows, heights):
                rw = sum(it[3] for it in r)
                xx = x0 + (x1 - x0 - rw) / 2
                for word, size, color, wd in r:
                    text(s, word, xx, y, wd, rh, size, color, True, anchor="middle", align="center")
                    xx += wd
                y += rh
        footer(s, right=f"{spec.get('total', 0)} answers")
        return s

    def s_results(spec):
        s, top = new_slide(spec)
        opts = spec["options"][:10]
        data = CategoryChartData()
        data.categories = [o["text"] for o in opts]
        data.add_series("Responses", [o["count"] for o in opts])
        x = body_x()
        panel(s, x, top - 0.05, W - 2 * x - (1.2 if theme_key == "corporate_professional" else 0), H - top - 0.85)
        frame = s.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, Inches(x + 0.2), Inches(top + 0.1),
                                   Inches(W - 2 * x - 0.4 - (1.2 if theme_key == "corporate_professional" else 0)),
                                   Inches(H - top - 1.15), data)
        chart = frame.chart
        chart.has_legend = False
        chart.has_title = False
        chart.value_axis.visible = False
        chart.value_axis.has_major_gridlines = False
        chart.category_axis.tick_labels.font.size = Pt(15)
        chart.category_axis.tick_labels.font.name = T["font"]
        chart.category_axis.tick_labels.font.color.rgb = rgb(T["fg"])
        chart.category_axis.format.line.color.rgb = rgb(T["panel_line"])
        plot = chart.plots[0]
        plot.gap_width = 55
        plot.vary_by_categories = False
        plot.has_data_labels = True
        plot.data_labels.font.size = Pt(16)
        plot.data_labels.font.bold = True
        plot.data_labels.font.name = T["font"]
        plot.data_labels.font.color.rgb = rgb(T["fg"])
        plot.data_labels.position = XL_LABEL_POSITION.OUTSIDE_END
        series = plot.series[0]
        for i in range(len(opts)):
            pt = series.points[i]
            pt.format.fill.solid()
            pt.format.fill.fore_color.rgb = rgb(T["bars"][i % len(T["bars"])])
        footer(s, right=f"{spec.get('total', 0)} responses")
        return s

    def s_thanks(spec):
        s = deck.slides.add_slide(blank)
        background(s, dark=theme_key == "modern_minimal")
        tk = theme_key
        title, sub = spec["title"], spec.get("subtitle", "")
        if tk == "modern_minimal":
            rect(s, 0.55, 0, W - 0.55, H, fill="#14213D")
            rect(s, W / 2 - 0.8, 4.1, 1.6, 0.09, fill="#FFB020")
            text(s, spec.get("kicker", ""), 1, 1.9, W - 2, 0.4, 14, "#FFB020", True, align="center", caps=True)
            text(s, title, 1, 2.4, W - 2, 1.6, 66, "#FFFFFF", True, align="center", anchor="middle")
            text(s, sub, 1, 4.4, W - 2, 0.5, 20, "#C7D2E4", align="center")
        elif tk == "creative_gradient":
            text(s, spec.get("kicker", ""), 1, 2.0, W - 2, 0.4, 14, "#FDE68A", True, align="center", caps=True)
            text(s, title, 1, 2.5, W - 2, 1.7, 72, "#FFFFFF", True, align="center", anchor="middle")
            text(s, sub, 1, 4.5, W - 2, 0.5, 20, "#F3E8FF", align="center")
        elif tk == "elegant_light":
            text(s, spec.get("kicker", ""), 1, 2.2, W - 2, 0.4, 13, "#8A5A3B", True, align="center", caps=True)
            text(s, title, 1, 2.7, W - 2, 1.5, 62, T["fg"], True, align="center", anchor="middle")
            rect(s, W / 2 - 1.5, 4.4, 1.2, 0.012, fill="#A67C52")
            rect(s, W / 2 + 0.3, 4.4, 1.2, 0.012, fill="#A67C52")
            text(s, "❦", W / 2 - 0.25, 4.22, 0.5, 0.4, 16, "#A67C52", align="center")
            text(s, sub, 1, 4.8, W - 2, 0.5, 18, T["muted"], align="center", italic=True)
        elif tk == "corporate_professional":
            rect(s, 0, 2.2, W, 2.4, fill="#0B5CAD")
            rect(s, 0, 4.6, W, 0.09, fill="#38BDF8")
            text(s, title, 0.9, 2.3, W - 3.2, 2.2, 64, "#FFFFFF", True, anchor="middle")
            text(s, sub, 0.9, 5.0, W - 3.5, 0.5, 20, "#0B5CAD", True)
        else:
            text(s, spec.get("kicker", ""), 1, 2.2, W - 2, 0.4, 13, "#D4AF37", True, align="center", caps=True)
            text(s, title, 1, 2.7, W - 2, 1.5, 66, T["fg"], True, align="center", anchor="middle")
            rect(s, W / 2 - 0.7, 4.4, 1.4, 0.05, fill="#D4AF37")
            text(s, sub, 1, 4.8, W - 2, 0.5, 18, "#D4AF37", align="center")
        return s

    renderers = {"title": s_title, "content": s_content, "mc": s_mc, "scale": s_scale, "quiz": s_quiz,
                 "cloud": s_cloud, "results": s_results, "thanks": s_thanks}
    for spec in specs:
        renderers[spec["kind"]](spec)
    out = io.BytesIO()
    deck.save(out)
    return out.getvalue()


# --------------------------------------------------------------------------- public API
def build_pptx(presentation, theme=None):
    """The presentation with its real results, in the chosen (or the presentation's own) theme."""
    key = normalize_theme(theme or presentation.theme)
    brand = presentation.brand_color if re.fullmatch(r"#[0-9A-Fa-f]{6}", presentation.brand_color or "") else None
    return _render(key, _specs_for(presentation), brand=brand)


def build_sample_pptx(theme):
    """A deck showing the eight slide designs of one theme with sample content."""
    key = theme if theme in THEMES else DEFAULT_THEME
    return _render(key, _sample_specs())
