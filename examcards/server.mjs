import {createServer} from 'node:http'
import {readFile,mkdir} from 'node:fs/promises'
import {fileURLToPath,pathToFileURL} from 'node:url'
import {extname} from 'node:path'
import {Store,telegramUser} from './storage.mjs'
import {generate,provider,Problem} from './ai.mjs'
import {poll} from './bot.mjs'

const types={'.js':'text/javascript','.mjs':'text/javascript','.css':'text/css','.html':'text/html; charset=utf-8',
  '.svg':'image/svg+xml','.png':'image/png','.woff2':'font/woff2','.wasm':'application/wasm'}
const dir=new URL('./site/dist/',import.meta.url)
async function readBody(req,max){
  let bytes=0
  const chunks=[]
  for await (const chunk of req){
    if((bytes+=chunk.length)>max)throw new Problem('Запрос слишком большой.',413)
    chunks.push(chunk)
  }
  try{
    const data=JSON.parse(Buffer.concat(chunks))
    if(data&&typeof data==='object')return data
  }catch{}
  throw new Problem('Проверьте данные.')
}

export function server(store,allowed,env=process.env){
  const bot=!!env.MNEMO_BOT_TOKEN
  const hosts=new Set(['127.0.0.1','localhost','[::1]'])
  if(env.MNEMO_URL)hosts.add(new URL(env.MNEMO_URL).hostname)
  return createServer(async(req,res)=>{
    res.setHeader('X-Content-Type-Options','nosniff')
    res.setHeader('Referrer-Policy','no-referrer')
    res.setHeader('Cache-Control','no-store')
    const send=(status,json)=>{
      res.writeHead(status,{'Content-Type':'application/json'})
      res.end(JSON.stringify(json))
    }
    try{
      const host=new URL('http://'+req.headers.host).hostname
      if(!hosts.has(host))throw new Problem('Неизвестный адрес.',403)
      const path=req.url.split('?')[0]
      if(!path.startsWith('/api/')){
        if(req.method!=='GET'&&req.method!=='HEAD')throw new Problem('Только чтение.',405)
        const file=path==='/'?'index.html':path.slice(1)
        if(!/^(?:vendor\/)?[a-zA-Z0-9][\w.-]+$/.test(file))throw new Problem('Не найдено.',404)
        let bytes
        try{bytes=await readFile(new URL(file,dir))}catch{throw new Problem('Не найдено.',404)}
        if(file==='index.html')bytes=Buffer.from(bytes.toString().replace('<html lang','<html data-backend lang'))
        if(file.startsWith('vendor/'))res.setHeader('Cache-Control','public, max-age=86400')
        res.writeHead(200,{'Content-Type':types[extname(file)]||'application/octet-stream','Content-Length':bytes.length})
        return res.end(bytes)
      }
      if(req.headers['x-mnemo']!=='1'||(req.headers.origin&&new URL(req.headers.origin).host!==req.headers.host))throw new Problem('Откройте сайт заново.',403)
      if(path==='/api/config')return send(200,{bot,ai:provider(env)})
      const post=req.method==='POST'
      if(bot&&post&&(path==='/api/login'||path==='/api/pair')){
        const body=await readBody(req,24000)
        const user=path==='/api/login'?telegramUser(body.data,env.MNEMO_BOT_TOKEN):store.lookup(body.code,'pair')
        if(!allowed.has(user))throw new Problem('Нет доступа. Проверьте код или откройте приложение через бота.',401)
        return send(200,{token:store.issue(user)})
      }
      const token=req.headers.authorization?.match(/^Bearer ([0-9a-f]{64})$/)?.[1]
      const user=bot&&store.lookup(token)
      if(bot&&!allowed.has(user))throw new Problem('Откройте приложение через бота или войдите повторно.',401)
      if(bot&&path==='/api/state'){
        if(req.method==='GET')return send(200,store.read(user))
        if(post)return send(200,store.write(user,await readBody(req,5100000)))
      }
      if(bot&&path==='/api/logout'&&post){store.revoke(token);return send(200,{ok:true})}
      if(path==='/api/generate'&&post){
        if(!bot&&(env.MNEMO_URL||!['127.0.0.1','::1'].includes(req.socket.remoteAddress)))throw new Problem('Сначала подключите Telegram.',403)
        return send(200,{cards:await generate(await readBody(req,22000000),env)})
      }
      throw new Problem('Не найдено.',404)
    }catch(e){
      if(e instanceof Problem)return send(e.status,{message:e.message})
      send(500,{message:'Не удалось выполнить запрос.'})
    }
  })
}
if(process.argv[1]&&pathToFileURL(process.argv[1]).href===import.meta.url){
  process.umask(0o077)
  try{process.loadEnvFile(fileURLToPath(new URL('./.env',import.meta.url)))}catch(e){if(e.code!=='ENOENT')throw e}
  const env=process.env
  const allowed=new Set((env.MNEMO_USERS||'').split(',').map(s=>s.trim()).filter(s=>/^[1-9]\d+$/.test(s)))
  const port=Number(env.MNEMO_PORT||4780)
  if(env.MNEMO_URL){
    const u=new URL(env.MNEMO_URL)
    if(!env.MNEMO_BOT_TOKEN||u.protocol!=='https:'||u.pathname!=='/'||u.search||u.hash||u.username||u.password)throw Error('Для Mini App нужны MNEMO_BOT_TOKEN и HTTPS-адрес в корне домена.')
  }
  let store
  if(env.MNEMO_BOT_TOKEN){
    const data=new URL('./data/',import.meta.url)
    await mkdir(data,{recursive:true})
    store=new Store(fileURLToPath(new URL('mnemo.sqlite',data)))
  }
  server(store,allowed,env).listen(port,'127.0.0.1',()=>{
    console.log('Мнемо · http://127.0.0.1:'+port+'/')
    if(store)poll(store,allowed,env).catch(e=>{console.error(e instanceof Problem?e.message:'Не удалось подключить Telegram.');process.exitCode=1})
  })
}
