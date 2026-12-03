# Getting Your NeetCode Refresh Token

NeetCode authenticates API requests with a Firebase ID token minted from a long-lived Firebase refresh token (`NEETCODE_REFRESH_TOKEN`).

## Steps (Browser DevTools Console)

1. Open [https://neetcode.io](https://neetcode.io) in your browser and make sure you are **logged in**.
2. Open **Developer Tools** (`F12`, or `Ctrl+Shift+I` on Windows/Linux / `Cmd+Option+I` on macOS) and switch to the **Console** tab.
3. If your browser blocks pasting into the console for the first time, type `allow pasting` and press **Enter**.
4. Copy and paste the following snippet into the logged-in `neetcode.io` browser console and press **Enter**:

```js
(async () => {
  if (!location.hostname.includes("neetcode.io")) {
    console.error("Open neetcode.io first (you must be logged in), then run this there.");
    return;
  }
  const db = await new Promise((res, rej) => {
    const r = indexedDB.open("firebaseLocalStorageDb");
    r.onerror = () => rej(r.error);
    r.onsuccess = () => res(r.result);
  });
  const rows = await new Promise((res, rej) => {
    const rq = db.transaction("firebaseLocalStorage", "readonly")
      .objectStore("firebaseLocalStorage").getAll();
    rq.onerror = () => rej(rq.error);
    rq.onsuccess = () => res(rq.result || []);
  });
  db.close();

  const candidates = (rows || []).filter(r => r?.value?.stsTokenManager?.refreshToken);
  if (!candidates.length) {
    console.error("No Firebase token found. Make sure you are logged in, refresh the page, then run again.");
    return;
  }
  const entry = candidates.find(r => String(r.fbase_key || "").includes("neetcode")) || candidates[0];
  const token = entry.value.stsTokenManager.refreshToken;
  const line = "NEETCODE_REFRESH_TOKEN=" + token;

  console.log("%c" + line, "color:#090;font-weight:bold;font-size:14px");
  console.log(`expires (access token): ${new Date(entry.value.stsTokenManager.expirationTime).toLocaleString()}`);
  try {
    await navigator.clipboard.writeText(line);
    console.log("✅ Copied! Just paste it into D:\\unisolve-monorepo\\.env");
  } catch {
    console.log("Select and copy the green line above into .env");
  }
  if (candidates.length > 1) console.info(`(${candidates.length} Firebase entries found — used the neetcode.io one)`);
})();
```

5. The script automatically copies `NEETCODE_REFRESH_TOKEN=...` to your clipboard (or prints it in green in the console if clipboard access is blocked). Paste that line into your root `.env` file.

> **Optional variables:** `NEETCODE_ID_TOKEN` (short-lived ~1 hour ID token, minted automatically from `NEETCODE_REFRESH_TOKEN`) and `NEETCODE_USERNAME` (informational label; the real handle is read from NeetCode) are both optional and do not need to be set.

> **Security:** Never commit your `.env` file or share your `NEETCODE_REFRESH_TOKEN`.
