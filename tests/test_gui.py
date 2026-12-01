"""The window in a real browser: sign-in from the launch link, a session, an approval click, the changes and
settings views, and no console errors or CSP violations. Skipped without Playwright and Chrome."""
import os
import shutil
import subprocess
import tempfile
import time
import unittest

from helpers import FakeModel, Server, have_gnoc_chat

CHROME = shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("chromium-browser")
try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover
    sync_playwright = None


@unittest.skipUnless(sync_playwright and CHROME and have_gnoc_chat(), "needs Playwright, Chrome and gnoc chat")
class Window(unittest.TestCase):
    def test_a_whole_session(self):
        model = FakeModel()
        srv = Server(engine=True, model=model)
        shots = os.environ.get("GNOC_CODE_SHOTS")
        errors = []
        try:
            repo = tempfile.mkdtemp(dir=srv.home)
            subprocess.run(["git", "init", "-q", repo], check=True)
            with sync_playwright() as p:
                b = p.chromium.launch(executable_path=CHROME, args=["--no-sandbox"])
                pg = b.new_page(viewport={"width": 1440, "height": 1000})
                pg.on("console", lambda m: errors.append(m.text) if m.type in ("error", "warning") else None)
                pg.on("pageerror", lambda e: errors.append(str(e)))
                pg.goto(f"{srv.origin}/#t={srv.token}")
                pg.wait_for_selector("#app:not([hidden])", timeout=10000)
                self.assertNotIn("#t=", pg.url, "the launch token stayed in the address bar")
                pg.click("#newSession2")
                pg.fill("#repoPath", repo)
                pg.click("#newForm button[type=submit]")
                # the page's CSP has no 'unsafe-eval', so the wait is a selector, never a string of script
                pg.wait_for_selector(".sess[aria-current=true] .t:text-is('New session')")
                pg.fill("#input", "please write a file hello.txt")
                pg.keyboard.press("Enter")
                pg.wait_for_selector(".ask", timeout=60000)
                self.assertFalse(os.path.exists(os.path.join(repo, "hello.txt")))
                if shots:
                    pg.screenshot(path=os.path.join(shots, "approval.png"))
                pg.click(".ask .btn.light")
                pg.wait_for_selector(".answer", timeout=60000)
                self.assertTrue(os.path.exists(os.path.join(repo, "hello.txt")))
                self.assertGreaterEqual(pg.locator(".card").count(), 1)
                time.sleep(0.5)
                if shots:
                    pg.screenshot(path=os.path.join(shots, "done.png"))
                pg.click("#openSettings")
                pg.wait_for_selector("#viewSettings:not([hidden])")
                ctx = b.new_context()
                other = ctx.new_page()
                other.goto(srv.origin + "/")
                other.wait_for_selector("#gate:not([hidden])", timeout=5000)
                b.close()
        finally:
            srv.cleanup()
            model.stop()
        self.assertEqual(errors, [])

    def test_commands_in_the_window(self):
        """Typing / lists the commands, a command's output shows as text, Plan first follows what gnoc chat says, a
        terminal-only command is refused in words, and none of it trips the page's CSP."""
        model = FakeModel()
        srv = Server(engine=True, model=model)
        shots = os.environ.get("GNOC_CODE_SHOTS")
        errors = []
        try:
            repo = tempfile.mkdtemp(dir=srv.home)
            subprocess.run(["git", "init", "-q", repo], check=True)
            with sync_playwright() as p:
                b = p.chromium.launch(executable_path=CHROME, args=["--no-sandbox"])
                pg = b.new_page(viewport={"width": 1440, "height": 1000})
                pg.on("console", lambda m: errors.append(m.text) if m.type in ("error", "warning") else None)
                pg.on("pageerror", lambda e: errors.append(str(e)))
                pg.goto(f"{srv.origin}/#t={srv.token}")
                pg.wait_for_selector("#app:not([hidden])", timeout=10000)
                pg.click("#newSession2")
                pg.fill("#repoPath", repo)
                pg.click("#newForm button[type=submit]")
                pg.wait_for_selector(".sess[aria-current=true]")

                # the menu: "/" lists, typing narrows, Enter completes a name typed in part
                pg.click("#input")
                pg.keyboard.type("/")
                pg.wait_for_selector("#cmdMenu:not([hidden]) .opt")
                self.assertGreater(pg.locator("#cmdMenu .opt").count(), 10)
                self.assertEqual(pg.locator("#cmdMenu .opt .u:text-is('/auto')").count(), 0)
                pg.keyboard.type("usa")
                pg.wait_for_selector("#cmdMenu .opt[aria-selected=true] .u:text-is('/usage')")
                self.assertEqual(pg.locator("#cmdMenu .opt").count(), 1)
                if shots:
                    pg.screenshot(path=os.path.join(shots, "command-menu.png"))
                pg.keyboard.press("Enter")
                self.assertEqual(pg.input_value("#input"), "/usage ")
                pg.wait_for_selector("#cmdMenu", state="hidden")
                pg.keyboard.press("Enter")
                pg.wait_for_selector(".output:has-text('context')", timeout=60000)
                pg.wait_for_selector(".you.cmd p:text-is('/usage')")
                pg.wait_for_selector("#sendBtn:not([disabled])")
                pg.wait_for_selector("#modelLabel:not(:empty)")
                pg.wait_for_selector("#ctxLabel:has-text('context')")

                # Plan first sends /plan on, and the button shows what gnoc chat then reports
                pg.click("#planBtn")
                pg.wait_for_selector("#planBtn[aria-pressed=true]", timeout=30000)
                pg.wait_for_selector("#sendBtn:not([disabled])")
                pg.click(".tab[data-tab=plan]")
                pg.wait_for_selector("#tabPlan:has-text('Plan mode is on')")
                pg.click("#planBtn")
                pg.wait_for_selector("#planBtn[aria-pressed=false]", timeout=30000)
                pg.wait_for_selector("#sendBtn:not([disabled])")

                # a command that stays in the terminal is refused in words, and Send works again after
                pg.fill("#input", "/skipperms on")
                pg.keyboard.press("Enter")
                pg.wait_for_selector(".line.err:has-text('terminal')")
                pg.wait_for_selector("#sendBtn:not([disabled])")
                self.assertEqual(pg.input_value("#input"), "/skipperms on", "a refused command stays to be edited")

                # Escape closes the menu and leaves the text; a slash later in a message opens nothing
                pg.fill("#input", "")
                pg.keyboard.type("/pl")
                pg.wait_for_selector("#cmdMenu:not([hidden])")
                pg.keyboard.press("Escape")
                pg.wait_for_selector("#cmdMenu", state="hidden")
                self.assertEqual(pg.input_value("#input"), "/pl")
                pg.fill("#input", "")
                pg.keyboard.type("look in src/")
                self.assertTrue(pg.locator("#cmdMenu").is_hidden())
                # the + link: pick two files, they are copied into the folder and named in the message box
                picked = tempfile.mkdtemp(dir=srv.tmp)
                for name, text in (("spec.md", "# spec\n"), ("my notes.txt", "n\n")):
                    with open(os.path.join(picked, name), "w") as fh:
                        fh.write(text)
                pg.fill("#input", "read")
                self.assertEqual(pg.get_attribute("#importLink", "href"), "#")
                with pg.expect_file_chooser() as chooser:
                    pg.click("#importLink")
                self.assertTrue(chooser.value.is_multiple())
                chooser.value.set_files([os.path.join(picked, "spec.md"), os.path.join(picked, "my notes.txt")])
                pg.wait_for_selector(".line:has-text('Imported spec.md')")
                pg.wait_for_selector(".line:has-text('Imported my notes.txt')")
                # the names go into the box once the last upload has answered, a moment after its line appears
                for _ in range(100):
                    if pg.input_value("#input") != "read":
                        break
                    time.sleep(0.05)
                self.assertEqual(pg.input_value("#input"), 'read @spec.md "my notes.txt" ')
                with open(os.path.join(repo, "spec.md")) as fh:
                    self.assertEqual(fh.read(), "# spec\n")
                self.assertTrue(os.path.exists(os.path.join(repo, "my notes.txt")))
                if shots:
                    pg.screenshot(path=os.path.join(shots, "commands.png"))
                b.close()
        finally:
            srv.cleanup()
            model.stop()
        # the refused /skipperms is a 409 by design, and the browser notes every failed request in its console
        self.assertEqual([e for e in errors if "status of 409" not in e], [])

    def test_new_session_folders(self):
        """A name makes a folder in Downloads; a missing full path is created only after "Create folder and start"."""
        srv = Server()
        shots = os.environ.get("GNOC_CODE_SHOTS")
        errors = []
        try:
            with sync_playwright() as p:
                b = p.chromium.launch(executable_path=CHROME, args=["--no-sandbox"])
                pg = b.new_page(viewport={"width": 1440, "height": 1000})
                pg.on("console", lambda m: errors.append(m.text) if m.type in ("error", "warning") else None)
                pg.on("pageerror", lambda e: errors.append(str(e)))
                pg.goto(f"{srv.origin}/#t={srv.token}")
                pg.wait_for_selector("#app:not([hidden])", timeout=10000)
                pg.click("#newSession2")
                self.assertEqual(pg.input_value("#repoPath"), "")
                pg.wait_for_selector(f"#newWhere:has-text('New folder: {srv.downloads}/gnoc-')")
                pg.fill("#repoPath", "landing page")
                pg.wait_for_selector(f"#newWhere:text-is('New folder: {srv.downloads}/landing page')")
                if shots:
                    pg.screenshot(path=os.path.join(shots, "new-session.png"))
                pg.click("#newGo")
                pg.wait_for_selector(".sess[aria-current=true]")
                self.assertTrue(os.path.isdir(os.path.join(srv.downloads, "landing page")))

                target = os.path.join(srv.home, "work", "api")
                pg.click("#newSession")
                pg.wait_for_selector("#newRecent .chip")             # the folder just made is offered again
                pg.fill("#repoPath", target)
                shown = "~/work/api"                                   # under home, shown the short way
                pg.wait_for_selector(f"#newWhere:text-is('{shown} does not exist yet. Start creates it.')")
                pg.wait_for_selector("#newGo:text-is('Create folder and start')")
                self.assertFalse(os.path.exists(target), "created before the yes")
                if shots:
                    pg.screenshot(path=os.path.join(shots, "create-folder.png"))
                pg.click("#newGo")
                pg.wait_for_selector("#newDialog:not([open])", state="attached")
                self.assertTrue(os.path.isdir(target))
                # an existing folder is opened, and a bad name is said before Start
                pg.click("#newSession")
                pg.fill("#repoPath", target)
                pg.wait_for_selector(f"#newWhere:text-is('Opens {shown}')")
                pg.wait_for_selector("#newGo:text-is('Start')")
                pg.fill("#repoPath", "what?")
                pg.wait_for_selector("#newWhere.bad:has-text('cannot use')")
                pg.click("#newCancel")

                # Browse: go into a folder, see repos marked, and Use one
                code = os.path.join(srv.home, "code")
                os.makedirs(os.path.join(code, "site", ".git"))
                os.makedirs(os.path.join(code, "notes"))
                pg.click("#newSession")
                pg.click("#browseBtn")
                pg.wait_for_selector("#places .chip:text-is('Home')")
                pg.click("#places .chip:text-is('Home')")
                pg.click("#dirs button.open:has(.name:text-is('code'))")
                pg.wait_for_selector("#dirs button.open:has(.name:text-is('site')) .tag:text-is('git')")
                if shots:
                    pg.screenshot(path=os.path.join(shots, "browse.png"))
                pg.click("#dirs li:has(.name:text-is('site')) button.use")
                pg.wait_for_selector("#browser", state="hidden")
                self.assertEqual(pg.input_value("#repoPath"), "~/code/site")
                pg.wait_for_selector("#newWhere:text-is('Opens ~/code/site')")
                pg.click("#newGo")
                pg.wait_for_selector("#newDialog:not([open])", state="attached")
                srv.login()
                st, state = srv.api("GET", "/api/state")
                self.assertIn(os.path.realpath(os.path.join(code, "site")), [x["repo"] for x in state["sessions"]])

                # A late answer never replaces the folder you clicked: hold the listing of "code" back, click
                # Downloads while it is on its way, and the list must still be Downloads' when it lands.
                def hold_code(route):
                    if "%2Fcode" in route.request.url and "site" not in route.request.url:
                        time.sleep(1.5)
                    route.continue_()
                pg.route("**/api/browse?*", hold_code)
                pg.click("#newSession")
                pg.click("#browseBtn")
                pg.click("#places .chip:text-is('Home')")
                pg.wait_for_selector("#dirs button.open:has(.name:text-is('code'))")
                pg.click("#dirs button.open:has(.name:text-is('code'))")
                pg.click("#places .chip:text-is('Downloads')")
                pg.wait_for_selector(f"#crumbs button:text-is('{os.path.basename(srv.downloads)}')")
                time.sleep(2)                                          # the held answer has landed by now
                self.assertEqual(pg.locator("#crumbs button").last.text_content(), os.path.basename(srv.downloads))
                pg.unroute("**/api/browse?*")
                pg.click("#newCancel")

                # New folder here: made where you are, and the session starts in it
                pg.click("#newSession")
                pg.click("#browseBtn")
                pg.wait_for_selector("#places .chip:text-is('Downloads')")
                pg.click("#places .chip:text-is('Downloads')")
                pg.wait_for_selector(f"#crumbs button:text-is('{os.path.basename(srv.downloads)}')")
                pg.click("#newHere")
                pg.fill("#newHereName", "fresh app")
                pg.click("#newHereGo")
                pg.wait_for_selector("#newDialog:not([open])", state="attached")
                self.assertTrue(os.path.isdir(os.path.join(srv.downloads, "fresh app")))
                b.close()
        finally:
            srv.cleanup()
        self.assertEqual(errors, [])

    def test_the_model_picker_lists_and_chooses_a_model(self):
        model = FakeModel()
        srv = Server(engine=True, model=model)
        errors = []
        shots = os.environ.get("GNOC_CODE_SHOTS")
        try:
            repo = tempfile.mkdtemp(dir=srv.home)
            subprocess.run(["git", "init", "-q", repo], check=True)
            with sync_playwright() as p:
                b = p.chromium.launch(executable_path=CHROME, args=["--no-sandbox"])
                pg = b.new_page(viewport={"width": 1440, "height": 1000})
                pg.on("console", lambda m: errors.append(m.text) if m.type in ("error", "warning") else None)
                pg.on("pageerror", lambda e: errors.append(str(e)))
                pg.goto(f"{srv.origin}/#t={srv.token}")
                pg.wait_for_selector("#app:not([hidden])", timeout=10000)
                pg.click("#newSession2")
                pg.fill("#repoPath", repo)
                pg.click("#newForm button[type=submit]")
                pg.wait_for_selector(".sess[aria-current=true]")
                # a first command starts the worker and gives the status line its model
                pg.fill("#input", "/usage")
                pg.keyboard.press("Enter")
                pg.wait_for_selector(".output", timeout=60000)
                pg.wait_for_selector("#modelLabel:not(:empty)")

                pg.click("#modelLabel")
                pg.wait_for_selector("#modelDialog[open]")
                pg.wait_for_selector("#modelList .mrow")
                self.assertGreaterEqual(pg.locator("#modelList .mrow").count(), 2)
                self.assertEqual(pg.locator("#modelList .mrow.current").count(), 1)
                if shots:
                    pg.screenshot(path=os.path.join(shots, "model-picker.png"))
                pg.click("#modelList .mrow:has-text('qwen3:8b')")
                pg.wait_for_selector("#modelDialog:not([open])", state="attached")
                pg.wait_for_selector(".you.cmd p:text-is('/model qwen3:8b')", timeout=30000)
                # reopening the picker shows the choice moved: the model label itself shortens the tag
                pg.click("#modelLabel")
                pg.wait_for_selector("#modelDialog[open]")
                pg.wait_for_selector("#modelList .mrow.current:has-text('qwen3:8b')", timeout=30000)
                pg.click("#modelCancel")
                if shots:
                    pg.hover(".sessrow")
                    pg.screenshot(path=os.path.join(shots, "session-actions.png"))
                b.close()
        finally:
            srv.cleanup()
            model.stop()
        self.assertEqual(errors, [])

    def test_a_session_can_be_archived_from_the_sidebar(self):
        srv = Server()
        errors = []
        try:
            repo = tempfile.mkdtemp(dir=srv.home)
            with sync_playwright() as p:
                b = p.chromium.launch(executable_path=CHROME, args=["--no-sandbox"])
                pg = b.new_page(viewport={"width": 1440, "height": 1000})
                pg.on("console", lambda m: errors.append(m.text) if m.type in ("error", "warning") else None)
                pg.on("pageerror", lambda e: errors.append(str(e)))
                pg.goto(f"{srv.origin}/#t={srv.token}")
                pg.wait_for_selector("#app:not([hidden])", timeout=10000)
                pg.click("#newSession2")
                pg.fill("#repoPath", repo)
                pg.click("#newForm button[type=submit]")
                pg.wait_for_selector(".sess[aria-current=true]")
                pg.on("dialog", lambda d: d.accept())
                pg.hover(".sessrow")
                pg.click(".sessx", force=True)
                pg.wait_for_selector("#viewEmpty:not([hidden])", timeout=10000)
                self.assertEqual(pg.locator(".sess").count(), 0)
                b.close()
        finally:
            srv.cleanup()
        self.assertEqual(errors, [])

    def test_the_window_says_when_the_server_went_away(self):
        srv = Server()
        try:
            repo = tempfile.mkdtemp(dir=srv.home)
            with sync_playwright() as p:
                b = p.chromium.launch(executable_path=CHROME, args=["--no-sandbox"])
                pg = b.new_page(viewport={"width": 1440, "height": 1000})
                pg.goto(f"{srv.origin}/#t={srv.token}")
                pg.wait_for_selector("#app:not([hidden])", timeout=10000)
                pg.click("#newSession2")
                pg.fill("#repoPath", repo)
                pg.click("#newForm button[type=submit]")
                pg.wait_for_selector(".sess[aria-current=true]")
                self.assertTrue(pg.locator("#netBanner").is_hidden())
                srv.stop()
                pg.wait_for_selector("#netBanner:not([hidden])", timeout=15000)
                b.close()
        finally:
            srv.cleanup()


if __name__ == "__main__":
    unittest.main()
