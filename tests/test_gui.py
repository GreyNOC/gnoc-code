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


if __name__ == "__main__":
    unittest.main()
