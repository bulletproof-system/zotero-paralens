import type { CompatibleLoginManager } from "../src/backend/credentials";
import { executeHidden } from "../src/backend/process";
import { executeBackendInstall } from "../src/backend/installProcess";
import { inspectUV } from "../src/backend/uvRuntime";
import { isBackendInstalled } from "../src/backend/installationStatus";
import { assert } from "chai";
import { getPref, setPref } from "../src/utils/prefs";
import { config } from "../package.json";

// Gecko exposes trusted mouse input on Window in newer versions and on
// nsIDOMWindowUtils in older versions. Both paths hit-test the actual menu.
function clickMenu(win: Window, menu: XULMenuListElement) {
  const { x, y, width, height } = menu.getBoundingClientRect();
  const cx = x + width / 2;
  const cy = y + height / 2;
  const chrome = win as Window & {
    synthesizeMouseEvent?: (type: string, x: number, y: number) => boolean;
  };
  for (const type of ["mousedown", "mouseup"]) {
    if (typeof chrome.synthesizeMouseEvent === "function") {
      chrome.synthesizeMouseEvent(type, cx, cy);
    } else {
      win.windowUtils.sendMouseEvent(type, cx, cy, 0, 1, 0);
    }
  }
}

describe("ParaLens uv startup", function () {
  it("completes startup and records uv detection status", function () {
    const instance = Zotero[config.addonInstance] as {
      data: {
        initialized: boolean;
        uv?: { available: boolean; path?: string };
      };
    };
    assert.isTrue(instance.data.initialized);
    assert.isTrue(
      Zotero.PreferencePanes.pluginPanes.some(
        (pane) => pane.pluginID === config.addonID,
      ),
    );
    assert.isBoolean(instance.data.uv?.available);
    assert.isNotNull(
      Zotero.getMainWindow().document.getElementById("paralens-translate-pdf"),
      "Menu must exist even if plugin is installed after the main window opens",
    );
    if (instance.data.uv?.available)
      assert.match(instance.data.uv.path ?? "", /uv(?:\.exe)?$/i);
  });

  it("installs the bundled backend to the writable Zotero profile", async function () {
    const instance = Zotero[config.addonInstance] as {
      data: { backendProjectDir?: string; backendInstallError?: string };
    };
    assert.isUndefined(instance.data.backendInstallError);
    const dir = PathUtils.join(PathUtils.profileDir, "paralens", "backend");
    assert.equal(instance.data.backendProjectDir, dir);
    for (const name of ["pyproject.toml", "worker.py", "mapping_adapter.py"]) {
      assert.isTrue(
        await IOUtils.exists(PathUtils.join(dir, name)),
        `missing ${name}`,
      );
    }
  });

  it("recognizes an installed Windows user uv with a native path", async function () {
    if (Services.appinfo.OS !== "WINNT") return;
    const home = Services.env.get("USERPROFILE");
    if (!home) return;
    const exe = PathUtils.join(home, ".local", "bin", "uv.exe");
    if (!(await IOUtils.exists(exe))) return;
    const executed = await executeHidden(exe, ["--version"]);
    assert.equal(
      executed,
      true,
      `uv executable probe failed: ${executed instanceof Error ? executed.name : String(executed)}`,
    );
    const status = await inspectUV();
    assert.isTrue(
      status.available,
      "An installed and executable uv must be detected",
    );
    assert.isTrue(status.path?.toLowerCase().endsWith("uv.exe"));
  });

  it("starts console executables and their child without a visible Windows console", async function () {
    const mockUV = Services.env.get("PARALENS_TEST_INSTALL_UV");
    if (Services.appinfo.OS !== "WINNT" || !mockUV) this.skip();
    const record = PathUtils.join(
      PathUtils.parent(mockUV),
      "hidden-process.txt",
    );
    assert.isFalse(await IOUtils.exists(record));
    assert.isTrue(await executeHidden(mockUV, ["--hidden-probe", record]));
    assert.deepEqual((await IOUtils.readUTF8(record)).trim().split(/\r?\n/), [
      "parent:false",
      "child:false",
    ]);
    let rejected = false;
    try {
      await executeHidden(mockUV, ["--exit-error"]);
    } catch {
      rejected = true;
    }
    assert.isTrue(rejected, "Nonzero native exits must not look successful");
  });

  it("captures installer output without a visible Windows console", async function () {
    const mockUV = Services.env.get("PARALENS_TEST_INSTALL_UV");
    if (Services.appinfo.OS !== "WINNT" || !mockUV) this.skip();
    const record = PathUtils.join(
      PathUtils.parent(mockUV)!,
      "hidden-install-process.txt",
    );
    const lines: string[] = [];
    assert.isTrue(
      await executeBackendInstall(mockUV, ["--hidden-probe", record], (line) =>
        lines.push(line),
      ),
    );
    assert.deepEqual((await IOUtils.readUTF8(record)).trim().split(/\r?\n/), [
      "parent:false",
      "child:false",
    ]);
    assert.isTrue(
      await executeBackendInstall(mockUV, ["--version"], (line) =>
        lines.push(line),
      ),
    );
    assert.include(lines, "uv 0.test-only");
    let rejected = false;
    try {
      await executeBackendInstall(mockUV, ["--exit-error"], () => {});
    } catch {
      rejected = true;
    }
    assert.isTrue(rejected);
  });

  it("saves logs in the plugin folder immediately after enabling the preference", async function () {
    const old = getPref("saveLogs");
    const pane = Zotero.PreferencePanes.pluginPanes.find(
      (p) => p.pluginID === config.addonID,
    );
    const win = Zotero.Utilities.Internal.openPreferences(pane!.id!) as Window;
    try {
      let toggle: HTMLInputElement | null = null;
      for (let i = 0; i < 50; i++) {
        toggle = win.document.getElementById(
          "paralens-save-logs",
        ) as HTMLInputElement | null;
        if (
          toggle &&
          win.document.getElementById("paralens-log-path")?.textContent
        )
          break;
        await Zotero.Promise.delay(100);
      }
      assert.isNotNull(toggle);
      const directory = PathUtils.join(
        PathUtils.profileDir,
        "paralens",
        "logs",
      );
      assert.include(
        win.document.getElementById("paralens-log-path")!.textContent!,
        directory,
      );
      toggle!.checked = true;
      toggle!.dispatchEvent(
        new (win as Window & { Event: typeof Event }).Event("change", {
          bubbles: true,
        }),
      );
      assert.isTrue(getPref("saveLogs"));
      let content = "";
      for (let i = 0; i < 50; i++) {
        if (await IOUtils.exists(directory)) {
          for (const file of await IOUtils.getChildren(directory)) {
            if (file.endsWith(".log")) content += await IOUtils.readUTF8(file);
          }
        }
        if (content.includes("日志保存已开启")) break;
        await Zotero.Promise.delay(100);
      }
      assert.include(content, "日志保存已开启");
      toggle!.checked = false;
      toggle!.dispatchEvent(
        new (win as Window & { Event: typeof Event }).Event("change", {
          bubbles: true,
        }),
      );
      assert.isFalse(getPref("saveLogs"));
    } finally {
      setPref("saveLogs", old);
      win.close();
    }
  });

  it("opens all four settings menus by mouse and saves the selected values", async function () {
    const pane = Zotero.PreferencePanes.pluginPanes.find(
      (p) => p.pluginID === config.addonID,
    );
    const win = Zotero.Utilities.Internal.openPreferences(pane!.id!) as Window;
    const old = {
      provider: getPref("provider"),
      model: getPref("model"),
      sourceLanguage: getPref("sourceLanguage"),
      targetLanguage: getPref("targetLanguage"),
    };
    try {
      for (
        let i = 0;
        i < 50 &&
        !win.document
          .getElementById("paralens-provider")
          ?.getAttribute("data-paralens-bound");
        i++
      )
        await Zotero.Promise.delay(100);
      const doc = win.document;
      win.focus();
      for (const [id, value] of [
        ["paralens-backend", "babeldoc"],
        ["paralens-source-language", "zh"],
        ["paralens-target-language", "en"],
        ["paralens-provider", "deepseek"],
      ]) {
        const menu = doc.getElementById(id) as XULMenuListElement;
        assert.isNotNull(menu, `${id} is mounted`);
        menu.scrollIntoView({ block: "center", behavior: "instant" });
        clickMenu(win, menu);
        const popup = menu.querySelector<XULMenuPopupElement>("menupopup");
        for (let i = 0; i < 40 && popup?.state !== "open"; i++)
          await Zotero.Promise.delay(50);
        assert.isTrue(
          popup?.state === "open",
          `${id} must open on mouse click`,
        );
        const item = popup!.querySelector(`menuitem[value="${value}"]`)!;
        popup!.activateItem(item);
        for (let i = 0; i < 40 && popup!.state !== "closed"; i++)
          await Zotero.Promise.delay(50);
        assert.equal(menu.value, value);
      }
      assert.equal(
        (doc.getElementById("paralens-model") as HTMLInputElement).value,
        "deepseek-flash",
      );
      (doc.getElementById("paralens-save") as HTMLButtonElement).click();
      for (
        let i = 0;
        i < 50 && !doc.getElementById("paralens-save-status")?.textContent;
        i++
      )
        await Zotero.Promise.delay(100);
      assert.equal(getPref("sourceLanguage"), "zh");
      assert.equal(getPref("targetLanguage"), "en");
      assert.equal(getPref("provider"), "deepseek");
    } finally {
      for (const key of Object.keys(old) as (keyof typeof old)[])
        setPref(key, old[key]);
      win.close();
    }
  });

  it("offers OpenCode Zen and Go with fixed endpoints and Chat Completions guidance", async function () {
    const pane = Zotero.PreferencePanes.pluginPanes.find(
      (p) => p.pluginID === config.addonID,
    );
    const win = Zotero.Utilities.Internal.openPreferences(pane!.id!)!;
    try {
      let provider: XULMenuListElement | null = null;
      for (let i = 0; i < 40; i++) {
        provider = win.document.getElementById(
          "paralens-provider",
        ) as XULMenuListElement | null;
        if (provider?.itemCount) break;
        await Zotero.Promise.delay(100);
      }
      assert.isNotNull(provider);
      const model = win.document.getElementById(
        "paralens-model",
      ) as HTMLInputElement;
      const base = win.document.getElementById(
        "paralens-base-url",
      ) as HTMLInputElement;
      const note = win.document.getElementById(
        "paralens-provider-note",
      ) as HTMLElement;
      for (const [id, endpoint] of [
        ["opencode", "https://opencode.ai/zen/v1"],
        ["opencode-go", "https://opencode.ai/zen/go/v1"],
      ]) {
        const item = provider!.querySelector<XULMenuItemElement>(
          `menuitem[value="${id}"]`,
        );
        assert.isNotNull(item);
        item!.doCommand();
        assert.equal(base.value, endpoint);
        assert.isTrue(base.readOnly);
        assert.equal(model.value, "");
        assert.isFalse(note.hidden);
        assert.include(note.textContent!, "Chat Completions");
      }
      provider!
        .querySelector<XULMenuItemElement>('menuitem[value="openai"]')!
        .doCommand();
      assert.isTrue(note.hidden);
    } finally {
      win.close();
    }
  });

  it("renders the uv and API provider settings page", async function () {
    const pane = Zotero.PreferencePanes.pluginPanes.find(
      (p) => p.pluginID === config.addonID,
    );
    assert.isString(pane?.id);
    const win = Zotero.Utilities.Internal.openPreferences(pane!.id!);
    assert.isNotNull(win);
    try {
      for (let i = 0; i < 40; i++) {
        const select = win!.document.getElementById(
          "paralens-provider",
        ) as XULMenuListElement | null;
        if (select?.itemCount) {
          assert.isAbove(select.itemCount, 2);
          assert.isNotNull(win!.document.getElementById("paralens-uv-status"));
          const backend = win!.document.getElementById(
            "paralens-backend",
          ) as XULMenuListElement;
          const install = win!.document.getElementById(
            "paralens-backend-install",
          ) as HTMLButtonElement;
          const concurrency = win!.document.getElementById(
            "paralens-concurrency",
          ) as HTMLInputElement;
          const qps = win!.document.getElementById(
            "paralens-qps",
          ) as HTMLInputElement;
          assert.equal(
            concurrency.value,
            String(getPref("translationConcurrency")),
          );
          assert.equal(qps.value, String(getPref("translationQps")));
          const autoRepair = win!.document.getElementById(
            "paralens-auto-repair",
          ) as HTMLInputElement;
          assert.isNotNull(autoRepair);
          assert.equal(autoRepair.checked, getPref("autoRepair") === true);
          assert.equal(concurrency.max, "16");
          assert.equal(qps.max, "10");
          assert.equal(backend.value, "babeldoc");
          assert.deepEqual(
            Array.from(backend.querySelectorAll("menuitem"), (item) =>
              item.getAttribute("value"),
            ),
            ["babeldoc"],
          );
          const project = (
            Zotero[config.addonInstance] as {
              data: { backendProjectDir?: string };
            }
          ).data.backendProjectDir;
          const installed = await isBackendInstalled(
            project,
            Services.appinfo.OS === "WINNT",
            (file) => IOUtils.exists(file),
            async (file, args) => (await executeHidden(file, args)) === true,
          );
          const backendStatus = win!.document.getElementById(
            "paralens-backend-status",
          );
          for (
            let j = 0;
            j < 300 && (!backendStatus?.textContent || install.disabled);
            j++
          )
            await Zotero.Promise.delay(100);
          assert.isNotEmpty(backendStatus?.textContent);
          assert.equal(install.hidden, installed);
          const reinstall = win!.document.getElementById(
            "paralens-backend-reinstall",
          ) as HTMLButtonElement;
          assert.isNotNull(reinstall);
          assert.isFalse(reinstall.hidden);
          assert.isFalse(reinstall.disabled);
          (
            win!.document.getElementById("paralens-save") as HTMLButtonElement
          ).click();
          for (let j = 0; j < 30; j++) {
            const message =
              win!.document.getElementById("paralens-save-status")
                ?.textContent || "";
            if (/Settings saved|设置已保存/.test(message)) return;
            await Zotero.Promise.delay(100);
          }
          assert.fail("ParaLens settings were not saved");
        }
        await Zotero.Promise.delay(100);
      }
      assert.fail("ParaLens preference panel did not initialize");
    } finally {
      win?.close();
    }
  });

  it("rejects invalid performance settings and persists independent concurrency and QPS", async function () {
    const old = [
      getPref("translationConcurrency"),
      getPref("translationQps"),
    ] as const;
    const oldAutoRepair = getPref("autoRepair");
    const pane = Zotero.PreferencePanes.pluginPanes.find(
      (p) => p.pluginID === config.addonID,
    );
    const win = Zotero.Utilities.Internal.openPreferences(pane!.id!)!;
    try {
      let concurrency: HTMLInputElement | null = null;
      for (let i = 0; i < 40; i++) {
        concurrency = win.document.getElementById(
          "paralens-concurrency",
        ) as HTMLInputElement | null;
        if (concurrency?.value) break;
        await Zotero.Promise.delay(100);
      }
      assert.isNotNull(concurrency);
      const qps = win.document.getElementById(
        "paralens-qps",
      ) as HTMLInputElement;
      const save = win.document.getElementById(
        "paralens-save",
      ) as HTMLButtonElement;
      const status = win.document.getElementById("paralens-save-status")!;
      concurrency!.value = "17";
      save.click();
      for (let i = 0; i < 30 && !/整数/.test(status.textContent || ""); i++)
        await Zotero.Promise.delay(100);
      assert.match(status.textContent || "", /整数/);
      assert.equal(getPref("translationConcurrency"), old[0]);
      const autoRepair = win.document.getElementById(
        "paralens-auto-repair",
      ) as HTMLInputElement;
      assert.isFalse(autoRepair.checked, "Automatic repair defaults to off");
      autoRepair.checked = true;
      concurrency!.value = "6";
      qps.value = "3";
      save.click();
      for (
        let i = 0;
        i < 30 && !/Settings saved|设置已保存/.test(status.textContent || "");
        i++
      )
        await Zotero.Promise.delay(100);
      assert.match(status.textContent || "", /Settings saved|设置已保存/);
      assert.equal(getPref("translationConcurrency"), 6);
      assert.equal(getPref("translationQps"), 3);
      assert.isTrue(getPref("autoRepair"));
      autoRepair.checked = false;
      status.textContent = "";
      save.click();
      for (
        let i = 0;
        i < 30 && !/Settings saved|设置已保存/.test(status.textContent || "");
        i++
      )
        await Zotero.Promise.delay(100);
      assert.isFalse(getPref("autoRepair"));
    } finally {
      win.close();
      setPref("translationConcurrency", old[0]);
      setPref("translationQps", old[1]);
      setPref("autoRepair", oldAutoRepair);
    }
  });

  it("offers installation when the selected backend is not installed", async function () {
    const instance = Zotero[config.addonInstance] as {
      data: { backendProjectDir?: string };
    };
    const oldDir = instance.data.backendProjectDir;
    // Only change the in-memory probe path; do not modify a real venv.
    instance.data.backendProjectDir = PathUtils.join(
      PathUtils.profileDir,
      "paralens",
      "missing-backend-for-ui-test",
    );
    const pane = Zotero.PreferencePanes.pluginPanes.find(
      (entry) => entry.pluginID === config.addonID,
    );
    let win: Window | undefined;
    try {
      win = Zotero.Utilities.Internal.openPreferences(pane!.id!) as Window;
      const install = () =>
        win!.document.getElementById(
          "paralens-backend-install",
        ) as HTMLButtonElement | null;
      const status = () =>
        win!.document.getElementById("paralens-backend-status")?.textContent ||
        "";
      for (let i = 0; i < 50 && (!install() || !status()); i++)
        await Zotero.Promise.delay(100);
      assert.isNotNull(install());
      assert.isFalse(
        install()!.hidden,
        "Missing backend must show the Install button",
      );
      assert.isFalse(
        install()!.disabled,
        "Install must be available for retry",
      );
      assert.match(status(), /未安装|not installed/);
    } finally {
      win?.close();
      instance.data.backendProjectDir = oldDir;
    }
  });

  it("installs a missing backend only after clicking Install", async function () {
    // This integration test requires the isolated runner's prepared backend
    // and mock uv. Ordinary CI must skip it before probing the backend.
    const mockUV = Services.env.get("PARALENS_TEST_INSTALL_UV");
    const record = Services.env.get("PARALENS_TEST_INSTALL_ARGS");
    if (!mockUV || !record) this.skip();
    const instance = Zotero[config.addonInstance] as {
      data: { backendProjectDir?: string; uv?: { available: boolean } };
    };
    const installedDir = instance.data.backendProjectDir;
    assert.isString(installedDir);
    assert.isTrue(
      await isBackendInstalled(
        installedDir,
        Services.appinfo.OS === "WINNT",
        (file) => IOUtils.exists(file),
        async (file, args) => (await executeHidden(file, args)) === true,
      ),
      "This test must use a prepared isolated venv",
    );
    const oldUV = instance.data.uv;
    let win: Window | undefined;
    try {
      instance.data.backendProjectDir = PathUtils.join(
        PathUtils.profileDir,
        "paralens",
        "missing-before-install-click",
      );
      const pane = Zotero.PreferencePanes.pluginPanes.find(
        (entry) => entry.pluginID === config.addonID,
      );
      win = Zotero.Utilities.Internal.openPreferences(pane!.id!) as Window;
      const button = () =>
        win!.document.getElementById(
          "paralens-backend-install",
        ) as HTMLButtonElement | null;
      for (
        let i = 0;
        i < 50 && (!button() || button()!.hidden || button()!.disabled);
        i++
      )
        await Zotero.Promise.delay(100);
      assert.isNotNull(button());
      assert.isFalse(button()!.hidden);
      assert.isFalse(button()!.disabled);
      assert.isFalse(
        await IOUtils.exists(record),
        "Opening settings must not install dependencies",
      );
      (
        win!.document.getElementById("paralens-uv-path") as HTMLInputElement
      ).value = mockUV;
      button()!.focus();
      button()!.click();
      for (
        let i = 0;
        i < 300 && (!button()!.hidden || !(await IOUtils.exists(record)));
        i++
      )
        await Zotero.Promise.delay(100);
      assert.isTrue(
        await IOUtils.exists(record),
        "Only an explicit click should run uv sync",
      );
      const progress = win!.document.getElementById(
        "paralens-backend-progress",
      ) as HTMLProgressElement;
      assert.isFalse(progress.hidden);
      assert.equal(progress.value, 100);
      assert.equal(
        win!.document.activeElement,
        win!.document.getElementById("paralens-backend"),
      );
      const provider = win!.document.getElementById(
        "paralens-provider",
      ) as XULMenuListElement;
      const originalProvider = provider.value;
      provider.focus();
      provider
        .querySelector<XULMenuItemElement>('menuitem[value="deepseek"]')!
        .doCommand();
      assert.equal(
        (win!.document.getElementById("paralens-model") as HTMLInputElement)
          .value,
        "deepseek-flash",
      );
      assert.equal(win!.document.activeElement, provider);
      provider
        .querySelector<XULMenuItemElement>(
          `menuitem[value="${originalProvider}"]`,
        )!
        .doCommand();
      const syncArgs = (await IOUtils.readUTF8(record)).trim().split(/\r?\n/);
      assert.deepEqual(syncArgs, [
        "sync",
        "--project",
        installedDir,
        "--python",
        "3.12",
      ]);
      assert.isTrue(
        button()!.hidden,
        "Install hides after the pinned venv is runnable",
      );
      assert.isFalse(button()!.disabled);
      assert.isFalse(
        (win!.document.getElementById("paralens-backend") as XULMenuListElement)
          .disabled,
      );
      assert.equal(instance.data.backendProjectDir, installedDir);
      const reinstall = win!.document.getElementById(
        "paralens-backend-reinstall",
      ) as HTMLButtonElement;
      assert.isFalse(
        reinstall.hidden,
        "Repair is available even with an installed backend",
      );
      const confirm = win!.confirm;
      let confirmation = "";
      try {
        win!.confirm = (message) => {
          confirmation = message || "";
          return false;
        };
        reinstall.click();
        await Zotero.Promise.delay(100);
        assert.match(confirmation, /重新安装|Reinstall/);
        assert.deepEqual(
          (await IOUtils.readUTF8(record)).trim().split(/\r?\n/),
          syncArgs,
          "Declining reinstall must not run uv",
        );
        win!.confirm = () => true;
        reinstall.click();
        assert.isTrue(reinstall.disabled, "Disable duplicate reinstall clicks");
        assert.isTrue(button()!.disabled);
        reinstall.click();
        const status = win!.document.getElementById("paralens-backend-status")!;
        for (
          let i = 0;
          i < 300 &&
          (reinstall.disabled ||
            !/重新安装完成|reinstalled/.test(status.textContent || ""));
          i++
        )
          await Zotero.Promise.delay(100);
        assert.match(status.textContent || "", /重新安装完成|reinstalled/);
        assert.isFalse(reinstall.disabled);
        assert.deepEqual(
          (await IOUtils.readUTF8(record)).trim().split(/\r?\n/),
          [...syncArgs, "--reinstall"],
        );
      } finally {
        win!.confirm = confirm;
      }
    } finally {
      win?.close();
      instance.data.backendProjectDir = installedDir;
      instance.data.uv = oldUV;
    }
  });

  it("can store, update and remove a disposable secret with Gecko's login manager", async function () {
    const origin = "https://paralens.invalid";
    const realm = "ParaLens translation API";
    const username = "__paralens_test_only__";
    const logins = Services.logins as CompatibleLoginManager;
    await logins.initializationPromise;
    // Do not rely on platform-specific Cc/Ci aliases in the test window.
    const login = Components.classes[
      "@mozilla.org/login-manager/loginInfo;1"
    ].createInstance(Components.interfaces.nsILoginInfo);
    login.init(
      origin,
      null as unknown as string,
      realm,
      username,
      "dummy-test-value",
    );
    const find = async () => {
      const matches: nsILoginInfo[] =
        typeof logins.searchLoginsAsync === "function"
          ? await logins.searchLoginsAsync({ origin, httpRealm: realm })
          : logins.findLogins(origin, null as unknown as string, realm);
      return matches.find((entry) => entry.username === username);
    };
    if (await find())
      throw new Error(
        "Test credential unexpectedly exists; refusing to overwrite it",
      );
    await logins.addLoginAsync(login);
    try {
      const stored = await find();
      assert.equal(stored?.password, "dummy-test-value");
      const replacement = login.clone();
      replacement.password = "updated-dummy-test-value";
      if (typeof logins.modifyLoginAsync === "function")
        await logins.modifyLoginAsync(stored!, replacement);
      else logins.modifyLogin(stored!, replacement);
      assert.equal((await find())?.password, "updated-dummy-test-value");
    } finally {
      const saved = await find();
      if (saved) {
        if (typeof logins.removeLoginAsync === "function")
          await logins.removeLoginAsync(saved);
        else logins.removeLogin(saved);
      }
    }
    assert.isUndefined(await find());
  });
});
