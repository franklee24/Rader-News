"""Test the published reader with the repository's two real snapshots."""
import json
from pathlib import Path
from playwright.sync_api import sync_playwright

with sync_playwright() as p:
    browser = p.chromium.launch(channel='chrome', headless=True)
    page = browser.new_page(is_mobile=True, has_touch=True)
    page.set_default_timeout(12000)
    errors = []
    page.on('pageerror', lambda e: errors.append(str(e)))
    url = 'http://127.0.0.1:8765/'
    a, b = [json.loads(Path('data', f).read_text()) for f in ('daily.json', 'b_daily.json')]
    expected = 'B' if b['generated_beijing'] >= a['generated_beijing'] else 'A'
    page.goto(url)
    page.wait_for_selector('#topgrid article')
    assert page.inner_text('#updated').startswith('纯AI' if expected=='A' else '人工AI')
    for w in (375, 320, 360, 390, 430, 768, 1280):
        page.set_viewport_size(dict(width=w, height=812))
        for menu in (False, True):
            if menu:
                page.click('#settingsButton')
                page.wait_for_selector('#settingsPanel')
            if w in (375, 320, 1280):
                page.screenshot(path=f'reader-{w}-{menu}.png')
            sizes = page.evaluate('[innerWidth,document.documentElement.scrollWidth,document.querySelector("#topgrid").offsetTop]')
            print(w, menu, sizes)
            assert sizes[0] == sizes[1] == w and sizes[2] < 180
            if menu:
                page.click('#settingsButton')
    page.set_viewport_size(dict(width=375, height=812))
    assert page.locator('#byTime,#byScore').count()==0
    times = page.locator('#topgrid article time').all_text_contents()
    print('Latest first:', times)
    assert times and all(x != '时间待核' for x in times)
    page.screenshot(path='reader-latest.png')
    assert page.evaluate('globalTop().length<=10 && globalTop().every(e=>Date.parse(e.published_at)>=periodBounds(DATA)[0] && Date.parse(e.published_at)<periodBounds(DATA)[1])')
    for choice in 'AB':
        page.click('#settingsButton')
        page.click('#variant'+choice)
        assert page.inner_text('#updated').startswith('纯AI' if choice=='A' else '人工AI')
    # Verify clicking both the radar icon and '雷达新闻' title triggers refresh animation & toast
    for selector in ('#brandRefreshBtn .brand-logo', '#brandRefreshBtn .brand-title span'):
        page.click(selector)
        assert page.evaluate('document.getElementById("brandRefreshBtn").classList.contains("is-refreshing")')
        page.wait_for_function('!document.getElementById("brandRefreshBtn").classList.contains("is-refreshing")')
        assert '雷达信号已刷新' in page.inner_text('#refreshToast')
    assert page.locator('#topgrid article time').count() > 0
    assert not errors, errors
