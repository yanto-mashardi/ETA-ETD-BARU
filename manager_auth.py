"""Password-only manager authentication; durable hashed sessions, no publisher token changes."""
import argparse
import getpass
import hashlib
import hmac
import logging
import os
import secrets
import sqlite3
import time
from pathlib import Path
from contextlib import contextmanager
from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field, StrictBool

router=APIRouter(prefix="/api/inspection/auth")
COOKIE="__Secure-bima2_manager"
COOKIE_PATH="/api/inspection"
ROUNDS=600_000
WEEK=7*86400
SHORT=12*3600
WINDOW=600
LIMIT=5
GLOBAL_LIMIT=30

def dbpath():
    return Path(os.getenv("BIMA2_MANAGER_AUTH_DB","/var/lib/bima2-manager/auth.sqlite"))

@contextmanager
def database(create=False):
    p=dbpath()
    if not create and not p.is_file():
        raise HTTPException(503,"Password administrator belum dikonfigurasi")
    conn=sqlite3.connect(p,timeout=10)
    conn.row_factory=sqlite3.Row
    try:
        yield conn
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()

def hash_password(password,salt=None):
    salt=salt or secrets.token_bytes(32)
    value=hashlib.pbkdf2_hmac("sha256",password.encode("utf-8"),salt,ROUNDS)
    return salt.hex()+":"+value.hex()

def verify(password,stored):
    try:
        salt,value=stored.split(":")
        return hmac.compare_digest(hash_password(password,bytes.fromhex(salt)).split(":")[1],value)
    except (ValueError,TypeError,AttributeError):
        return False

def check_password(password):
    if not 12<=len(password)<=128 or password.isspace():
        raise ValueError("Password baru harus 12–128 karakter")

def initialize(password,reset=False):
    check_password(password)
    p=dbpath()
    with database(create=True) as db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS credential (id INTEGER PRIMARY KEY CHECK(id=1), password_hash TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS sessions (digest TEXT PRIMARY KEY, expires INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS attempts (client TEXT NOT NULL, attempted INTEGER NOT NULL);
        CREATE INDEX IF NOT EXISTS attempt_time ON attempts(attempted);
        """)
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM credential WHERE id=1").fetchone() and not reset:
            raise ValueError("Password sudah diatur; gunakan reset jika diperlukan")
        db.execute("INSERT INTO credential VALUES(1,?) ON CONFLICT(id) DO UPDATE SET password_hash=excluded.password_hash",(hash_password(password),))
        db.execute("DELETE FROM sessions")
        db.execute("DELETE FROM attempts")
    p.chmod(0o600)

def digest(raw):
    return hashlib.sha256(raw.encode("ascii")).hexdigest()

def secure(request):
    # Uvicorn accepts forwarded scheme only from its trusted reverse proxy.
    if request.url.scheme!="https":
        raise HTTPException(403,"Akses Manager wajib menggunakan HTTPS")

def csrf(request):
    secure(request)
    if request.headers.get("X-BIMA2-Manager")!="1" or request.headers.get("Sec-Fetch-Site")=="cross-site":
        raise HTTPException(403,"Permintaan lintas situs ditolak")
    origin=request.headers.get("Origin")
    if origin and origin.rstrip("/") != str(request.base_url).rstrip("/"):
        raise HTTPException(403,"Origin tidak sesuai")

def session_digest(request):
    raw=request.cookies.get(COOKIE,"")
    if len(raw)!=43 or not raw.isascii():
        raise HTTPException(401,"Sesi tidak aktif")
    return digest(raw)

def admin(request:Request):
    # The public and machine publisher APIs keep their own authentication.
    secure(request)
    if request.method not in ("GET","HEAD","OPTIONS"):
        csrf(request)
    key=session_digest(request)
    with database() as db:
        row=db.execute("SELECT expires FROM sessions WHERE digest=?",(key,)).fetchone()
    if not row or row["expires"]<=int(time.time()):
        raise HTTPException(401,"Sesi tidak aktif")
    return key

def authenticate(db,request,password):
    now=int(time.time())
    client=request.client.host if request.client else "unknown"
    db.execute("DELETE FROM attempts WHERE attempted<=?",(now-WINDOW,))
    local=db.execute("SELECT count(*) FROM attempts WHERE client=?",(client,)).fetchone()[0]
    total=db.execute("SELECT count(*) FROM attempts").fetchone()[0]
    if local>=LIMIT or total>=GLOBAL_LIMIT:
        return 429
    row=db.execute("SELECT password_hash FROM credential WHERE id=1").fetchone()
    if not row: return 503
    if not verify(password,row["password_hash"]):
        db.execute("INSERT INTO attempts VALUES(?,?)",(client,now))
        return 401
    db.execute("DELETE FROM attempts WHERE client=?",(client,))
    return 200

def deny(code):
    if code==429:raise HTTPException(429,"Terlalu banyak percobaan. Coba kembali setelah 10 menit.",headers={"Retry-After":"600"})
    if code==503:raise HTTPException(503,"Password administrator belum dikonfigurasi")
    if code!=200:raise HTTPException(401,"Password salah")

def create_session(db,remember):
    now=int(time.time())
    db.execute("DELETE FROM sessions WHERE expires<=?",(now,))
    db.execute("DELETE FROM sessions WHERE digest IN (SELECT digest FROM sessions ORDER BY expires DESC LIMIT -1 OFFSET 31)")
    raw=secrets.token_urlsafe(32)
    duration=WEEK if remember else SHORT
    db.execute("INSERT INTO sessions VALUES(?,?)",(digest(raw),now+duration))
    return raw,duration

def set_cookie(response,raw,duration,remember):
    response.set_cookie(COOKIE,raw,max_age=duration if remember else None,httponly=True,secure=True,samesite="strict",path=COOKIE_PATH)
    response.headers["Cache-Control"]="no-store"

def clear_cookie(response):
    response.delete_cookie(COOKIE,path=COOKIE_PATH,secure=True,httponly=True,samesite="strict")
    response.headers["Cache-Control"]="no-store"

class Login(BaseModel):
    password:str=Field(min_length=1,max_length=128)
    remember:StrictBool=True

class PasswordChange(BaseModel):
    current_password:str=Field(min_length=1,max_length=128)
    new_password:str=Field(min_length=12,max_length=128)

@router.post("/login")
def login(body:Login,request:Request,response:Response):
    csrf(request)
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        code=authenticate(db,request,body.password)
        if code==200:
            old=request.cookies.get(COOKIE,"")
            if len(old)==43 and old.isascii():db.execute("DELETE FROM sessions WHERE digest=?",(digest(old),))
            raw,duration=create_session(db,body.remember)
    deny(code)
    set_cookie(response,raw,duration,body.remember)
    logging.info("Manager login successful")
    return {"authenticated":True,"expires_in":duration}

@router.get("/session")
def session(request:Request,response:Response):
    admin(request)
    response.headers["Cache-Control"]="no-store"
    return {"authenticated":True}

@router.post("/logout")
def logout(request:Request,response:Response):
    csrf(request)
    raw=request.cookies.get(COOKIE,"")
    if len(raw)==43 and raw.isascii():
        with database() as db:db.execute("DELETE FROM sessions WHERE digest=?",(digest(raw),))
    clear_cookie(response)
    return {"authenticated":False}

@router.post("/password")
def change_password(body:PasswordChange,request:Request,response:Response):
    key=admin(request)
    try:check_password(body.new_password)
    except ValueError as exc:raise HTTPException(422,str(exc))
    if body.new_password==body.current_password:raise HTTPException(422,"Gunakan password baru yang berbeda")
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        if not db.execute("SELECT 1 FROM sessions WHERE digest=? AND expires>?",(key,int(time.time()))).fetchone():
            raise HTTPException(401,"Sesi tidak aktif")
        code=authenticate(db,request,body.current_password)
        if code==200:
            db.execute("UPDATE credential SET password_hash=? WHERE id=1",(hash_password(body.new_password),))
            db.execute("DELETE FROM sessions")
            db.execute("DELETE FROM attempts")
    deny(code)
    clear_cookie(response)
    logging.info("Manager password changed; all sessions revoked")
    return {"authenticated":False}

def main():
    os.umask(0o077)
    p=argparse.ArgumentParser()
    p.add_argument("action",choices=("init","reset","check"))
    a=p.parse_args()
    if a.action=="check":
        with database() as db:
            if not db.execute("SELECT 1 FROM credential WHERE id=1").fetchone():raise SystemExit("Password missing")
        print("Manager password configured")
        return
    if a.action=="init" and dbpath().exists():
        with database() as db:
            if db.execute("SELECT 1 FROM credential WHERE id=1").fetchone():
                print("Manager password already configured");return
    password=getpass.getpass("Password administrator baru (min. 12 karakter): ")
    confirmation=getpass.getpass("Ulangi password: ")
    if password!=confirmation:raise SystemExit("Password tidak sama")
    initialize(password,reset=a.action=="reset")
    print("Password administrator tersimpan.")

if __name__=="__main__":main()
