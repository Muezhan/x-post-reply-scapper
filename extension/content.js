// Reads what is already on screen. No scrolling, clicking or network requests.
(() => {
  let path = '';
  let ticks = 0;
  let ended = false;

  const box = document.createElement('div');
  box.id = 'capture-box';
  box.style.cssText = 'position:fixed;left:8px;bottom:8px;z-index:99999;padding:6px 10px;' +
    'background:#111;color:#fff;font:13px sans-serif;border-radius:6px';
  const status = document.createElement('span');
  const button = (label, onClick) => {
    const el = document.createElement('button');
    el.textContent = label;
    el.style.marginLeft = '8px';
    el.addEventListener('click', onClick);
    return el;
  };
  const allPosts = async () => Object.fromEntries(
    Object.entries(await chrome.storage.local.get(null))
      .filter(([key]) => key.startsWith('post:'))
      .map(([key, value]) => [key.slice(5), value]));

  box.append(status, button('Export', async () => {
    const link = document.createElement('a');
    link.href = URL.createObjectURL(
      new Blob([JSON.stringify(await allPosts())], { type: 'application/json' }));
    link.download = `xcapture-${Date.now()}.json`;
    link.click();
  }), button('Clear', async () => {
    if (confirm('Delete all captured posts from the extension? Export and import first.')) {
      await chrome.storage.local.clear();
    }
  }));
  document.body.append(box);

  const tick = async () => {
    if (location.pathname !== path) {
      path = location.pathname;
      ticks = 0;
      ended = false;
    }
    const match = path.match(/^\/[^/]+\/status\/(\d+)\/?$/);
    // Wait after navigating so the previous page's tweets are gone.
    if (!match || ++ticks < 3) {
      status.textContent = match ? 'Loading...' : 'Open a post to capture';
      return;
    }
    const id = match[1];
    const key = `post:${id}`;
    const entry = (await chrome.storage.local.get(key))[key] || { post: null, replies: {} };
    if (!ended) {
      const result = parseTweets(SELECTORS);
      if (location.pathname !== path) return;
      for (const tweet of result.tweets) {
        if (tweet.id === id) entry.post = tweet;
        else if (BigInt(tweet.id) > BigInt(id)) entry.replies[tweet.id] = tweet;
      }
      ended = result.end;
      if (entry.post && entry.post.images.length) {
        await chrome.storage.local.set({ [key]: entry });
      }
    }
    if (!entry.post) {
      status.textContent = 'Post not detected: scroll to the top. Nothing saved yet';
    } else if (!entry.post.images.length) {
      status.textContent = 'No image: not saved';
    } else {
      const count = Object.keys(entry.replies).length;
      status.textContent = `${count} replies${ended ? ' (end)' : ''} | ` +
        `${Object.keys(await allPosts()).length} posts`;
    }
  };

  const loop = async () => {
    // Reloading the extension orphans the copy running in open tabs: retire it.
    if (!chrome.runtime?.id) {
      box.remove();
      return;
    }
    try {
      await tick();
    } catch (error) {
      if (chrome.runtime?.id) console.error(error);
    }
    setTimeout(loop, 700);
  };
  loop();
})();
