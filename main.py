import os
import discord
from discord import app_commands
from discord.ext import commands
import uvicorn
from fastapi import FastAPI, Request, Form
from fastapi.responses import HTMLResponse, RedirectResponse
import httpx
import asyncpg
import asyncio

# --- 設定 ---
TOKEN = os.getenv("BOT_TOKEN")
CLIENT_ID = os.getenv("CLIENT_ID")
CLIENT_SECRET = os.getenv("CLIENT_SECRET")
REDIRECT_URI = os.getenv("REDIRECT_URI") # https://your-app.koyeb.app/callback
HCAPTCHA_SECRET = os.getenv("HCAPTCHA_SECRET")
DATABASE_URL = os.getenv("DATABASE_URL")

# --- Bot初期化 ---
intents = discord.Intents.default()
intents.members = True
bot = commands.Bot(command_prefix="!", intents=intents)

# --- FastAPI初期化 ---
app = FastAPI()

# データベース接続
async def get_db():
    return await asyncpg.connect(DATABASE_URL)

@bot.event
async def on_ready():
    await bot.tree.sync()
    print(f"Logged in as {bot.user}")

# --- Discordコマンド ---
@bot.tree.command(name="auth", description="認証パネルを表示")
@app_commands.describe(role="付与するロール")
async def auth(interaction: discord.Interaction, role: discord.Role):
    embed = discord.Embed(
        title=f"#{role.name} を取得するには認証してください",
        description="下のボタンから認証ページへ進んでください。",
        color=0xff0000
    )
    # OAuth2 URLの生成 (guilds.joinを含める)
    url = f"https://discord.com/api/oauth2/authorize?client_id={CLIENT_ID}&redirect_uri={REDIRECT_URI}&response_type=code&scope=identify+email+guilds.join"
    
    view = discord.ui.View()
    view.add_item(discord.ui.Button(label="認証ボタン", url=url))
    await interaction.response.send_message(embed=embed, view=view)

@bot.tree.command(name="userinfo", description="ユーザー情報を表示")
async def userinfo(interaction: discord.Interaction, member: discord.Member):
    conn = await get_db()
    row = await conn.fetchrow("SELECT email FROM users WHERE user_id = $1", str(member.id))
    await conn.close()
    
    if row:
        await interaction.response.send_message(f"{member.mention} のメールアドレス: `{row['email']}`", ephemeral=True)
    else:
        await interaction.response.send_message("データが見つかりません。", ephemeral=True)

@bot.tree.command(name="join", description="ユーザーをサーバーに招待")
async def join(interaction: discord.Interaction, guild_id: str, limit: int):
    await interaction.response.defer()
    conn = await get_db()
    rows = await conn.fetch("SELECT user_id, access_token FROM users LIMIT $1", limit)
    await conn.close()

    count = 0
    async with httpx.AsyncClient() as client:
        for row in rows:
            url = f"https://discord.com/api/v10/guilds/{guild_id}/members/{row['user_id']}"
            headers = {"Authorization": f"Bot {TOKEN}", "Content-Type": "application/json"}
            data = {"access_token": row['access_token']}
            res = await client.put(url, headers=headers, json=data)
            if res.status_code in [201, 204]:
                count += 1
    
    await interaction.followup.send(f"{count} 人を招待しました。")

# --- Web サーバー (OAuth2 & hCaptcha) ---
@app.get("/callback")
async def callback(code: str):
    # 1. 認可コードをトークンに交換
    async with httpx.AsyncClient() as client:
        res = await client.post("https://discord.com/api/oauth2/token", data={
            "client_id": CLIENT_ID, "client_secret": CLIENT_SECRET,
            "grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT_URI
        })
        token_data = res.json()
        
        # 2. ユーザー情報取得
        user_res = await client.get("https://discord.com/api/users/@me", headers={
            "Authorization": f"Bearer {token_data['access_token']}"
        })
        user_info = user_res.json()

    # 3. 認証ページ（hCaptcha付き）へリダイレクト
    # 実務上はここでセッションに保存して遷移させます
    return HTMLResponse(content=open("index.html").read().replace("USER_ID", user_info['id']).replace("ACCESS_TOKEN", token_data['access_token']).replace("EMAIL", user_info['email']).replace("NAME", user_info['username']))

@app.post("/verify")
async def verify(user_id: str = Form(...), access_token: str = Form(...), email: str = Form(...), name: str = Form(...), captcha: str = Form(alias="h-captcha-response")):
    # hCaptcha検証
    async with httpx.AsyncClient() as client:
        res = await client.post("https://hcaptcha.com/siteverify", data={"secret": HCAPTCHA_SECRET, "response": captcha})
        if not res.json().get("success"):
            return "Captcha verification failed."

    # DB保存
    conn = await get_db()
    await conn.execute("""
        INSERT INTO users (user_id, username, email, access_token) 
        VALUES ($1, $2, $3, $4) 
        ON CONFLICT (user_id) DO UPDATE SET access_token = $4
    """, user_id, name, email, access_token)
    await conn.close()

    return "認証完了！Discordに戻ってください。"

# --- 起動処理 ---
async def start():
    config = uvicorn.Config(app, host="0.0.0.0", port=8000)
    server = uvicorn.Server(config)
    await asyncio.gather(bot.start(TOKEN), server.serve())

if __name__ == "__main__":
    asyncio.run(start())
