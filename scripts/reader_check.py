"""Check a generated package in isolated offline Chromium profiles."""
import json

from playwright.sync_api import expect, sync_playwright


def inspect_reader(browser, package, output, lessons, width, height):
    context = browser.new_context(viewport={"width": width, "height": height}, offline=True)
    page = context.new_page()
    page.set_default_timeout(5000)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto((package / "index.html").as_uri())
    page.locator("#start").click()
    heading = page.locator("#content h2")
    checks = 0
    for index, lesson in enumerate(lessons):
        if index:
            page.get_by_role("button", name="下一讲", exact=True).click()
        expect(heading).to_have_text(lesson["title"])
        paragraph = page.locator('#content [data-reading-anchor="section-0-paragraph-0"]')
        expect(paragraph).to_be_visible()
        expect(paragraph).to_have_text(lesson["sections"][0]["paragraphs"][0])
        if not index:
            page.screenshot(path=output / f"lesson-{width}.png")
        check = lesson.get("check")
        if check:
            box = page.locator(".check-box")
            expect(box.locator(":scope > p").first).to_have_text(check["question"])
            expect(box.locator("details[open]")).to_have_count(0)
            for label, key in (("给我一点提示", "hint"), ("展开参考思路", "answer")):
                box.get_by_text(label, exact=True).click()
                expect(box.get_by_text(check[key], exact=True).first).to_be_visible()
            if not checks:
                box.evaluate("e => window.scrollTo(0, e.getBoundingClientRect().top + scrollY - 80)")
                page.screenshot(path=output / f"check-{width}.png")
            checks += 1
        if page.evaluate("document.documentElement.scrollWidth > innerWidth"):
            raise AssertionError(f"Horizontal overflow at {width}px, lesson {index + 1}")
    if checks != len(lessons):
        raise AssertionError("No self-check with hint and answer to exercise")
    expect(page.locator(".package-recap")).to_be_visible()
    note = f"临时续读验证 {width}"
    page.locator("#lesson-note").fill(note)
    page.get_by_role("button", name="保存笔记", exact=True).click()
    page.locator("#review-check").check()
    page.reload()
    page.locator("#continue").click()
    expect(heading).to_have_text(lessons[-1]["title"])
    expect(page.locator("#lesson-note")).to_have_value(note)
    expect(page.locator("#review-check")).to_be_checked()
    context.close()
    if errors:
        raise AssertionError(errors)
    return {"width": width, "lessons": len(lessons), "checks": checks, "resumed": True}


def verify(package, output):
    package = package.resolve()
    lessons = json.loads((package / "book.json").read_text(encoding="utf-8"))["lessons"]
    output.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        results = [inspect_reader(browser, package, output, lessons, width, height)
                   for width, height in ((1440, 1000), (390, 844))]
        browser.close()
    return results
