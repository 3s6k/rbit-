import os
import asyncio
import discord
from discord.ext import commands
from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse
import uvicorn
import httpx
import asyncpg

# --- 設定 (Koyebの環境変数から取得) ---
TOKEN = os.getenv("BOT_TOKEN")
DATABASE_URL = os.getenv("DATABASE_URL")
# OAuth2設定
CLIENT_ID = os.getenv("CLIENT_ID")
CLIENT_SECRET = os.getenv("CLIENT_SECRET")
REDIRECT_URI = os.getenv("REDIRECT_URI")
HCAPTCHA_SECRET = os.getenv("HCAPTCHA_SECRET")
HCAPTCHA_SITEKEY = os.getenv("HCAPTCHA_SITEKEY")

# --- Botの設定 ---
intents = discord.Intents.default()
intents.members = True # ロール付与に必要
bot = commands.Bot(command_prefix="!", intents=intents)

# --- Webサーバー(FastAPI)の設定 ---
app = FastAPI()

# 起動時にDB接続とテーブル作成を行う関数
async def init_db():
    conn = await asyncpg.connect(DATABASE_URL)
    await conn.execute('''
        CREATE TABLE IF NOT EXISTS users (
            user_id TEXT PRIMARY KEY,
            username TEXT,
            email TEXT,
            access_token TEXT
        )
    ''')
    return conn

# --- Botコマンド ---
@bot.tree.command(name="auth", description="認証パネルを出す")
async def auth(interaction: discord.Interaction, role: discord.Role):
    embed = discord.Embed(title=f"#{role.name} 取得用認証", color=0xff0000)
    url = f"https://discord.com/api/oauth2/authorize?client_id={CLIENT_ID}&redirect_uri={REDIRECT_URI}&response_type=code&scope=identify+email+guilds.join"
    view = discord.ui.View()
    view.add_item(discord.ui.Button(label="認証する", url=url))
    await interaction.response.send_message(embed=embed, view=view)

# --- Webサイト側の処理 ---
@app.get("/callback")
async def callback(code: str):
    # HTML内の変数を置換して表示（実際はJinja2などを使うと楽です）
    html_content = f"""
    <html>
    <script src="https://js.hcaptcha.com/1/api.js" async defer></script>
    <body>
        <h2>hCaptchaを解いて認証を完了してください</h2>
        <form action="/verify" method="POST">
            <input type="hidden" name="code" value="{code}">
            <div class="h-captcha" data-sitekey="{HCAPTCHA_SITEKEY}"></div>
            <input type="submit" value="認証確定">
        </form>
    </body>
    </html>
    """
    return HTMLResponse(content=html_content)

@app.post("/verify")
async def verify(code: str = Form(...), captcha: str = Form(alias="h-captcha-response")):
    # 1. hCaptcha検証
    async with httpx.AsyncClient() as client:
        cap_res = await client.post("https://hcaptcha.com/siteverify", data={{"secret": HCAPTCHA_SECRET, "response": captcha}})
        if not cap_res.json().get("success"): return "Captcha Failed"

    # 2. Discordトークン取得 & ユーザー情報取得
    async with httpx.AsyncClient() as client:
        res = await client.post("https://discord.com/api/oauth2/token", data={{
            "client_id": CLIENT_ID, "client_secret": CLIENT_SECRET,
            "grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT_URI
        }})
        data = res.json()
        u_res = await client.get("https://discord.com/api/users/@me", headers={{"Authorization": f"Bearer {{data['access_token']}} "}})
        user = u_res.json()

    # 3. DB保存
    conn = await asyncpg.connect(DATABASE_URL)
    await conn.execute("INSERT INTO users (user_id, username, email, access_token) VALUES ($1,$2,$3,$4) ON CONFLICT (user_id) DO UPDATE SET access_token=$4", 
                       user['id'], user['username'], user['email'], data['access_token'])
    await conn.close()
    
    return "認証完了！Discordに戻ってください。"

# --- 両方を同時に動かすメイン関数 ---
async def main():
    await init_db() # 最初にテーブル作成
    
    # Webサーバーの設定
    config = uvicorn.Config(app, host="0.0.0.0", port=8000)
    server = uvicorn.Server(config)
    
    # 同時実行
    await asyncio.gather(
        bot.start(TOKEN),
        server.serve()
    )

if __name__ == "__main__":
    asyncio.run(main())
