"""Vue 和问答 API 的本地启动入口。"""

from qa.router.web import create_app

app = create_app()


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=8000)
