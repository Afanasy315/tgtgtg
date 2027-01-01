import {card,clean,extract,norm,addCards} from './core.mjs'
import {pipeline,env} from './vendor/transformers.min.js'
env.allowLocalModels=false
env.backends.onnx.wasm.wasmPaths=new URL('./vendor/',import.meta.url).href
env.backends.onnx.wasm.numThreads=1

async function model(task,name,revision,status) {
  status('Подготовка модели…')
  try{
    return await pipeline(task,name,{revision,dtype:'q8',device:'wasm',
      progress_callback:p=>{if(p.status==='progress'&&p.total>1000000)status('Загрузка модели · '+Math.round(p.progress)+'%')}
    })
  }catch{throw Error('Модель не загрузилась. Проверьте доступ к Hugging Face и свободную память или выберите текстовый конспект.')}
}
export async function transcribe(file,status) {
  let audio
  try{
    const ctx=new OfflineAudioContext(1,1,16000)
    audio=await ctx.decodeAudioData(await file.arrayBuffer())
  }catch{throw Error('Не удалось прочитать запись. Попробуйте MP3 или WAV.')}
  const asr=await model('automatic-speech-recognition','onnx-community/whisper-base','27a07b4b52b3a4c5886134bb4320e93e1a4bbc7c',status)
  try{
    const data=audio.getChannelData(0)
    status('Распознаю речь…')
    const out=await asr(data,{language:'russian',task:'transcribe',chunk_length_s:28,stride_length_s:4})
    return out.text
  } finally {await asr.dispose()}
}
export async function matchQuestions(docs,existing,status){
  const questions=docs.filter(d=>d.program).flatMap(d=>extract([d]))
  const notes=docs.filter(d=>!d.program)
  const fragments=notes.flatMap(d=>d.text.split(/\n+|(?<=[.!?])\s+(?=[А-ЯA-Z])/u)
    .map(clean).filter(s=>s.length>=12&&!s.endsWith('?')).map(s=>({source:d.name,text:s})))
  for(const c of existing)if(c.a)fragments.push({source:c.source,text:c.q.includes('____')?c.q.replace('____',c.a):c.q+' '+c.a})
  if(!questions.length||!fragments.length)throw Error('Добавьте конспект и раскройте «Вопросы к экзамену». Вставьте каждый вопрос с новой строки.')
  if(questions.length+fragments.length>500)throw Error('Для поиска по смыслу разделите материал на части до 500 предложений и вопросов.')
  const embed=await model('feature-extraction','Xenova/multilingual-e5-small','761b726dd34fb83930e26aab4e9ac3899aa1fa78',status)
  try{
    const rows=[...questions.map(c=>'query: '+c.q),...fragments.map(f=>'passage: '+f.text)]
    const vectors=[]
    for(let i=0;i<rows.length;i+=6){
      status('Сопоставляю фрагменты · '+Math.min(i+6,rows.length)+' из '+rows.length)
      const block=await embed(rows.slice(i,i+6).map(s=>s.slice(0,600)),{pooling:'mean',normalize:true})
      vectors.push(...block.tolist())
      block.dispose()
    }
    const deck={cards:[]}
    for(let i=0;i<questions.length;i++){
      const q=questions[i]
      const scores=fragments.map((f,j)=>({f,sim:vectors[i].reduce((a,n,k)=>a+n*vectors[questions.length+j][k],0)}))
      const best=scores.sort((a,b)=>b.sim-a.sim)[0]
      const hit=best.sim>=0.83 && best.f.text.length<=2000 && norm(best.f.text)!==norm(q.q)
      addCards(deck,[q.a?q:card(q.q,hit?best.f.text:'',hit?best.f.source+' · сверить по тексту':q.source,q.topic)])
    }
    return deck.cards
  }finally{await embed.dispose()}
}
