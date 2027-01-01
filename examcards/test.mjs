import assert from 'node:assert/strict'
import test from 'node:test'
import {createHmac} from 'node:crypto'
import {once} from 'node:events'
import {Store,telegramUser} from './storage.mjs'
import {server} from './server.mjs'
import {generate} from './ai.mjs'
import {handler} from './bot.mjs'
import {documents} from './documents.mjs'
import {initial,card,subject,addCards,extract,ready,grade,quizOptions,validState} from './site/dist/core.mjs'
import JSZip from './site/dist/vendor/jszip.min.js'

const material=(text,name='Лекция')=>({text,name})
test('Ответы, определения, пропуски и темы',()=>{
  const rows=extract([material('Глава 2. Зачёт\nПериод? Время одного колебания\nЧто такое частота?\nОтвет: Число колебаний в единицу времени\nАмплитуда — максимальное отклонение.\nБитва произошла в 1380 году.\nСкорость\tПуть за единицу времени')])
  assert.equal(rows.length,5)
  assert.deepEqual(rows.map(c=>c.a),['Время одного колебания','Число колебаний в единицу времени','максимальное отклонение.','1380','Путь за единицу времени'])
  assert.equal(rows[3].q,'Битва произошла в ____ году.')
  assert.ok(rows.every(c=>c.topic==='Глава 2. Зачёт'))
})
test('Экзаменационный список сопоставляется с другим файлом и с последующей загрузкой',()=>{
  const exam=material('Вопросы к экзамену\n1. Что такое митоз?\n2. Что такое мейоз?','Программа')
  const fact=material('Митоз — деление клетки.')
  const cards=extract([exam,fact])
  assert.equal(cards.length,2)
  assert.equal(cards[0].a,'деление клетки.')
  assert.equal(cards[1].a,'')
  assert.ok(!ready(cards[1]))
  assert.match(cards[0].source,/Лекция/)
  const d=subject('Биология')
  addCards(d,extract([exam]))
  addCards(d,extract([fact],d.cards))
  assert.equal(d.cards[0].a,'деление клетки.')
  assert.equal(addCards(d,extract([fact],d.cards)),0)
  assert.equal(extract([exam],extract([fact]))[0].a,'деление клетки.')
})
test('Квиз, интервалы, история и валидация',()=>{
  const state=initial(),d=state.decks[0],c=d.cards[0]
  assert.ok(validState(state))
  const choices=quizOptions(c,d)
  assert.equal(choices.length,4)
  assert.ok(choices.includes(c.a))
  grade(state,c,0,0)
  assert.equal(ready(c,599999),false)
  assert.equal(ready(c,600000),true)
  grade(state,c,1,600000)
  assert.equal(c.due,87000000)
  grade(state,c,1,87000000)
  assert.equal(c.due,87000000+3*86400000)
  assert.equal(state.history.reduce((n,h)=>n+h.correct,0),2)
  assert.ok(validState(state))
  c.id='" onclick="bad'
  assert.ok(!validState(state))
})
test('Word и UTF-8',async()=>{
  const f=new JSZip()
  f.file('word/document.xml','<w:document><w:p><w:t>Клетка</w:t><w:t> — единица живого.</w:t></w:p></w:document>')
  const docs=await documents('Лекция.docx',await f.generateAsync({type:'nodebuffer'}))
  assert.equal(extract(docs)[0].a,'единица живого.')
  assert.equal((await documents('Лекция.txt',Buffer.from('Зачёт')))[0].text,'Зачёт')
})
function initData(token,timestamp){
  const user=JSON.stringify({id:123})
  const secret=createHmac('sha256','WebAppData').update(token).digest()
  const hash=createHmac('sha256',secret).update('auth_date='+timestamp+'\nuser='+user).digest('hex')
  return new URLSearchParams({user,hash,auth_date:timestamp}).toString()
}
test('Подпись Telegram, допустимое время и одноразовый код',()=>{
  const now=Date.now(),raw=initData('tok',Math.floor(now/1000))
  assert.equal(telegramUser(raw,'tok',now),'123')
  assert.equal(telegramUser(raw.replace('123','456'),'tok',now),null)
  assert.equal(telegramUser(raw,'bad',now),null)
  assert.equal(telegramUser(raw,'tok',now+3700000),null)
  assert.equal(telegramUser(raw+'&user=x','tok',now),null)
  const db=new Store(':memory:')
  const code=db.issue('123','pair')
  assert.equal(db.lookup(code),null)
  assert.equal(db.lookup(code,'pair'),'123')
  assert.equal(db.lookup(code,'pair'),null)
  db.db.close()
})
test('Состояние изолировано, устаревшая вкладка не затирает изменения',()=>{
  const db=new Store(':memory:')
  const r=db.read('1')
  r.state.decks.push(subject('Сопромат'))
  db.write('1',r)
  assert.throws(()=>db.write('1',r),{status:409})
  assert.equal(db.read('1').state.decks.length,1)
  assert.equal(db.read('2').state.decks.length,0)
  db.db.close()
})
test('Телеграм-бот, файл, квиз, доступ и синхронизация',async()=>{
  const db=new Store(':memory:'),sent=[]
  const handle=handler(db,new Set(['123']),{MNEMO_URL:'https://example.org'},{
    async call(method,data){sent.push({method,data});return {message_id:sent.length}},
    async download(){return Buffer.from('Скорость — путь за единицу времени.\nСила — мера взаимодействия тел.')}
  })
  const post=(text,extra={},id=123)=>handle({message:{text,chat:{type:'private',id},from:{id},...extra}})
  await post('/start')
  assert.equal(sent.at(-1).data.reply_markup.inline_keyboard[0][0].web_app.url,'https://example.org')
  await post('/subject Физика')
  await post('',{document:{file_name:'Конспект.txt'}})
  assert.equal(db.read('123').state.decks[0].cards.length,2)
  await post('/quiz')
  const msg=sent.at(-1).data
  assert.equal(msg.reply_markup.inline_keyboard[0].length,2)
  const press={callback_query:{message:{message_id:sent.length,chat:{type:'private',id:123}},from:{id:123},data:'pick:0'}}
  await handle(press)
  await handle(press)
  assert.equal(db.read('123').state.history[0].total,1)
  await post('/subject История',{},456)
  assert.equal(db.read('456').state.decks.length,0)
  db.db.close()
})
test('Ключ только на сервере, Google Search проверяет источники, Ollama локально',async()=>{
  const input={name:'Тема',docs:[material('Планеты')]}
  const text=JSON.stringify([{q:'Спутник Земли?',a:'Луна',topic:'Космос',source:'Слайд 1'}])
  const gemini={MNEMO_GEMINI_KEY:'testing'}
  let body
  const mock=async(url,opts)=>{
    assert.ok(!url.includes('testing'))
    body=JSON.parse(opts.body)
    assert.equal(opts.headers['x-goog-api-key'],'testing')
    return Response.json({candidates:[{content:{parts:[{text}]}}]})
  }
  assert.equal((await generate(input,gemini,mock))[0].a,'Луна')
  assert.equal(body.generationConfig.responseMimeType,'application/json')
  await assert.rejects(generate({...input,search:true},gemini,mock),/источники/)
  assert.ok(body.tools[0].google_search)
  const cards=await generate(input,{MNEMO_OLLAMA_MODEL:'local'},async(url,opts)=>{
    assert.ok(url.startsWith('http://127.0.0.1:11434/'))
    assert.equal(JSON.parse(opts.body).stream,false)
    return Response.json({message:{content:text}})
  })
  assert.match(cards[0].source,/Ollama/)
})
test('Сайт, Mini App и браузер по коду работают с одной базой',async t=>{
  const db=new Store(':memory:')
  const http=server(db,new Set(['123']),{MNEMO_BOT_TOKEN:'tok'})
  http.listen(0,'127.0.0.1')
  t.after(()=>{http.close();db.db.close()})
  await once(http,'listening')
  const origin='http://127.0.0.1:'+http.address().port
  const call=(path,body,token)=>fetch(origin+'/api/'+path,{method:body?'POST':'GET',headers:{'X-Mnemo':'1',...(token?{Authorization:'Bearer '+token}:{})},body:body?JSON.stringify(body):null})
  assert.match(await (await fetch(origin)).text(),/data-backend/)
  assert.equal((await fetch(origin+'/.env')).status,404)
  assert.equal((await call('state')).status,401)
  const login=await call('login',{data:initData('tok',Math.floor(Date.now()/1000))})
  const {token}=await login.json()
  const state=await (await call('state',null,token)).json()
  const d=subject('Telegram')
  d.cards.push(card('Язык?','Русский'))
  state.state.decks.push(d)
  assert.equal((await call('state',state,token)).status,200)
  const {token:browser}=await (await call('pair',{code:db.issue('123','pair')})).json()
  const copy=await (await call('state',null,browser)).json()
  assert.equal(copy.state.decks[0].cards[0].q,'Язык?')
  assert.equal((await call('state',state,token)).status,409)
  await call('logout',{},browser)
  assert.equal((await call('state',null,browser)).status,401)
})
