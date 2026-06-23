import json
import re
import subprocess
import sys
import time
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parents[1]
IMAGES_DIR = BASE_DIR / "assets" / "images"
POST_FILE = BASE_DIR / "post.json"
PUBLISH_URL = "https://creator.xiaohongshu.com/publish/publish?source=official&from=menu&target=image"


def run_browser_use(*args: str, check: bool = True) -> str:
    result = subprocess.run(
        ["browser-use", *args],
        check=check,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    output = result.stdout.strip()
    if output:
        print(output)
    return output


def find_image_input_id(state: str) -> str:
    match = re.search(r"\[(\d+)\]<input type=file accept=.*?\.(?:jpg|jpeg|png|webp)", state, re.I)
    if not match:
        raise RuntimeError("没有在页面里找到图片上传 input，请确认当前是小红书图文发布页。")
    return match.group(1)


def open_publish_page() -> None:
    run_browser_use("close", check=False)
    output = run_browser_use("--headed", "open", PUBLISH_URL, check=False)
    if "different config" in output or "Session 'default' is already running" in output:
        run_browser_use("close", check=False)
        run_browser_use("--headed", "open", PUBLISH_URL, check=False)


# 先检查页面里有没有图片上传 input，如果没有，则点击“上传图文”按钮
def ensure_image_publish_page() -> str:
    state = run_browser_use("state")
    if re.search(r"<input type=file accept=.*?\.(?:jpg|jpeg|png|webp)", state, re.I):
        return state

    if "上传图文" in state:
        match = re.search(r"\[(\d+)\]<div[^>]*>\s*\n\s*\[\d+\]<span[^>]*>\s*\n\s*上传图文", state)
        if not match:
            match = re.search(r"\[(\d+)\].*?上传图文", state, re.S)
        if match:
            print("当前不是图片上传页，点击“上传图文”。")
            run_browser_use("click", match.group(1), check=False)
            time.sleep(2)
            state = run_browser_use("state")
            if re.search(r"<input type=file accept=.*?\.(?:jpg|jpeg|png|webp)", state, re.I):
                return state

    raise RuntimeError("没有在页面里找到图片上传 input，请确认当前是小红书图文发布页。")


def all_images() -> list[Path]:
    images = sorted(
        path
        for path in IMAGES_DIR.iterdir()
        if path.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp"}
    )
    if not images:
        raise RuntimeError(f"没有在 {IMAGES_DIR} 找到图片。")
    return images


#利用Chrome DevTools Protocol 的 DOM.setFileInputFiles，一次性传入多张图片，使用CDP
# 把本地图片路径组成一个 list，然后通过 CDP 找到页面中的 file input，最后把整个 list 作为 files 参数传进去
def upload_images_with_cdp(images: list[Path]) -> bool: 
    files = [str(image_path) for image_path in images]  #先把所有图片路径整理成列表，因为CDP需要一个文件列表
    print("\n尝试通过 CDP 一次性上传所有图片...")
    

    # DOM.setFileInputFiles 本身支持传入多个文件路径：
    commands = [
        "cdp = browser._run(browser._session.get_or_create_cdp_session())",
        "doc = browser._run(cdp.cdp_client.send.DOM.getDocument(params={'depth': -1, 'pierce': True}, session_id=cdp.session_id))",
        "node = browser._run(cdp.cdp_client.send.DOM.querySelector(params={'nodeId': doc['root']['nodeId'], 'selector': \"input[type='file'][accept*='.jpg']\"}, session_id=cdp.session_id))",
        (
            "browser._run(cdp.cdp_client.send.DOM.setFileInputFiles("
            f"params={{'nodeId': node['nodeId'], 'files': {json.dumps(files)}}}, "
            "session_id=cdp.session_id))"
        ),
        "print('uploaded all files via CDP')",
    ]

    try:
        for command in commands:
            run_browser_use("python", command)
    except Exception as exc:
        print(f"CDP 多图上传失败，将回退到 browser-use upload：{exc}")
        return False

    time.sleep(6)
    return True


def upload_images(image_input_id: str, images: list[Path]) -> None:
    if upload_images_with_cdp(images):
        return

    print("\nCDP 不可用，回退为逐张上传。")
    for image_path in images:
        print(f"\n上传图片：{image_path}")
        run_browser_use("upload", image_input_id, str(image_path))
        time.sleep(2)


def fill_post(title: str, content: str) -> None:
    js = f"""
    (() => {{
      const title = {json.dumps(title, ensure_ascii=False)};
      const content = {json.dumps(content, ensure_ascii=False)};

      const setText = (el, value) => {{
        if (!el) return false;
        el.focus();
        if (el.tagName === "INPUT" || el.tagName === "TEXTAREA") {{
          el.value = value;
        }} else {{
          el.innerText = value;
        }}
        el.dispatchEvent(new InputEvent("input", {{ bubbles: true }}));
        el.dispatchEvent(new Event("change", {{ bubbles: true }}));
        return true;
      }};

      const candidates = Array.from(document.querySelectorAll("input, textarea, [contenteditable='true']"))
        .filter((el) => {{
          const type = (el.getAttribute("type") || "").toLowerCase();
          return !["file", "hidden", "submit", "button"].includes(type);
        }});

      const titleEl = candidates.find((el) => {{
        const text = `${{el.getAttribute("placeholder") || ""}} ${{el.getAttribute("data-placeholder") || ""}}`;
        return /标题|title/i.test(text);
      }}) || candidates[0];

      const contentEl = candidates.find((el) => {{
        const text = `${{el.getAttribute("placeholder") || ""}} ${{el.getAttribute("data-placeholder") || ""}}`;
        return /正文|描述|分享|内容|content/i.test(text);
      }}) || candidates.find((el) => el !== titleEl);

      return {{
        titleFilled: setText(titleEl, title),
        contentFilled: setText(contentEl, content),
        fields: candidates.length
      }};
    }})()
    """
    run_browser_use("eval", js)


def click_topic_button() -> bool:
    click_topic_js = """
    (() => {
      const byId = document.querySelector("#topicBtn");
      if (byId) {
        byId.click();
        return true;
      }

      const nodes = Array.from(document.querySelectorAll("button, [role='button'], div, span"))
        .filter((el) => (el.innerText || el.textContent || "").trim() === "话题");
      if (!nodes[0]) return false;
      nodes[nodes.length - 1].click();
      return true;
    })()
    """
    output = run_browser_use("eval", click_topic_js, check=False)
    time.sleep(1)
    return "true" in output.lower() or "clicked" in output.lower()


def topic_search_input_id() -> str:
    state = run_browser_use("state", check=False)
    input_match = re.search(r"\[(\d+)\]<input[^>]*placeholder=[^>\n]*(?:搜索|话题)", state)
    if input_match:
        return input_match.group(1)

    input_matches = re.findall(r"\[(\d+)\]<input[^>]*type=text", state)
    return input_matches[-1] if input_matches else ""


def choose_best_topic(search_term: str, added_topics: set[str]) -> str:
    state = run_browser_use("state", check=False)
    candidates = re.findall(
        r"\[(\d+)\][^\n]*\n\s*([#\u4e00-\u9fffA-Za-z0-9_ -]{2,30})",
        state,
    )
    stop_words = {
        "话题",
        "用户",
        "表情",
        "添加话题",
        "活动详情",
        "更多",
        "搜索",
        "取消",
        "确定",
    }

    scored: list[tuple[int, str, str]] = []
    for element_id, raw_text in candidates:
        text = raw_text.strip().lstrip("#")
        if not text or text in stop_words or text in added_topics:
            continue
        score = 0
        if text == search_term:
            score += 100
        if search_term in text or text in search_term:
            score += 50
        for token in ["卡内基", "梅隆", "CMU", "留学", "美国", "大学", "校园"]:
            if token in search_term and token in text:
                score += 10
        if score > 0:
            scored.append((score, element_id, text))

    if not scored:
        return ""

    scored.sort(reverse=True)
    element_id, text = scored[0][1], scored[0][2]
    run_browser_use("click", element_id, check=False)
    time.sleep(1)
    return text


def add_topics(search_terms: list[str], target_count: int = 2) -> None:
    if not search_terms:
        return

    if not click_topic_button():
        raise RuntimeError("没有找到“话题”按钮，已停止发布。")

    input_id = topic_search_input_id()
    if not input_id:
        raise RuntimeError("没有找到话题搜索输入框，已停止发布。")

    added_topics: set[str] = set()
    for search_term in search_terms:
        if len(added_topics) >= target_count:
            break

        print(f"\n搜索话题：{search_term}")
        run_browser_use("input", input_id, search_term, check=False)
        time.sleep(2)

        chosen = choose_best_topic(search_term, added_topics)
        if chosen:
            added_topics.add(chosen)
            print(f"已添加话题：{chosen}")

            if len(added_topics) < target_count:
                click_topic_button()
                input_id = topic_search_input_id()
            continue

        print(f"没有找到合适话题：{search_term}")

    print(f"话题添加结果：{len(added_topics)}/{target_count}，{sorted(added_topics)}")
    if len(added_topics) < target_count:
        raise RuntimeError("没有添加够 2 个真实话题，已停止发布。")



#滚动到页面底部；找文本是 发布、发布笔记、立即发布 的按钮；找到就点击；找不到就报错；点击后再尝试处理 确认发布、仍要发布、确定、确认 这些弹窗按钮。
def click_publish() -> None:
    js = """
    (() => {
      window.scrollTo(0, document.body.scrollHeight);

      const labels = ["发布", "发布笔记", "立即发布"];
      const buttons = Array.from(document.querySelectorAll("button, [role='button'], div, span, a"));
      const button = buttons.find((el) => labels.includes((el.innerText || el.textContent || "").trim()));

      if (!button) return false;
      button.click();
      return true;
    })()
    """
    output = run_browser_use("eval", js)
    if "true" not in output.lower():
        raise RuntimeError("没有找到发布按钮。")

    time.sleep(2)
    for label in ["确认发布", "仍要发布", "确定", "确认"]:
        confirm_js = f"""
        (() => {{
          const label = {json.dumps(label, ensure_ascii=False)};
          const nodes = Array.from(document.querySelectorAll("button, [role='button'], div, span"))
            .filter((el) => (el.innerText || el.textContent || "").trim() === label);
          if (!nodes[0]) return false;
          nodes[nodes.length - 1].click();
          return true;
        }})()
        """
        output = run_browser_use("eval", confirm_js, check=False)
        if "true" in output.lower():
            break


def wait_for_publish_area() -> None:
    for _ in range(20):
        output = run_browser_use(
            "eval",
            """
            (() => {
              const text = document.body.innerText || "";
              const hasPublish = text.includes("发布");
              const hasTitle = /标题|填写标题|添加标题/.test(text);
              const hasUploadProgress = /上传中|处理中|加载中/.test(text);
              return { hasPublish, hasTitle, hasUploadProgress };
            })()
            """,
            check=False,
        )
        if "hasPublish': True" in output or '"hasPublish":true' in output:
            return
        time.sleep(2)


def main() -> None:
    if not POST_FILE.exists():
        raise RuntimeError(f"没有找到 {POST_FILE}。")

    post = json.loads(POST_FILE.read_text(encoding="utf-8"))
    topics = post.get("tags", [])
    content = post["content"]

    print("打开小红书图文发布页...")
    open_publish_page()

    print("\n如果页面要求登录/验证码，请在打开的浏览器里手动完成。完成后回到这里按 Enter。")
    input()

    state = ensure_image_publish_page()
    image_input_id = find_image_input_id(state)
    images = all_images()

    print(f"\n准备上传 {len(images)} 张图片。")
    upload_images(image_input_id, images)
    time.sleep(8)

    print("\n填写标题和正文...")
    fill_post(post["title"], content)
    time.sleep(3)
    add_topics(topics)
    time.sleep(2)
    wait_for_publish_area()

    print("\n点击发布...")
    click_publish()

    print("\n已执行发布点击。下面打印当前页面状态，方便确认是否成功或是否还有提示。")
    run_browser_use("state", check=False)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)