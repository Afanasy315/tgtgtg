import {execFile} from 'node:child_process'
import {mkdtemp,readFile,writeFile,rm} from 'node:fs/promises'
import {tmpdir} from 'node:os'
import {join} from 'node:path'
import {promisify} from 'node:util'
import JSZip from './site/dist/vendor/jszip.min.js'
import Core from './site/dist/vendor/tesseract-core-lstm.js'
import {office,extension,transcript,pictures,sound} from './site/dist/files.mjs'
import {Problem} from './ai.mjs'

const run=promisify(execFile)
async function recognize(data){
  const engine=await Core({TesseractProgress(){}})
  for(const lang of ['rus','eng']){
    const file=lang+'.traineddata'
    engine.FS.writeFile('/'+file,await readFile(new URL('./site/dist/vendor/'+file,import.meta.url)))
  }
  const api=new engine.TessBaseAPI()
  try{
    engine.FS.writeFile('/input',data)
    if(api.Init(null,'rus+eng',1,null)!==0||api.SetImageFile(1,0)!==0)throw new Problem('Не удалось распознать фото.')
    return api.GetUTF8Text()
  }finally{api.End();engine.destroy(api)}
}
export async function documents(name,data){
  const ext=extension(name)
  const text=async()=>{
    if(pictures.includes(ext))return recognize(data)
    if(['docx','pptx','odt'].includes(ext))return office(JSZip,data)
    if(['txt','md','tsv','srt','vtt'].includes(ext)){
      let str=data.toString('utf8')
      if(str.includes('�'))str=new TextDecoder('windows-1251').decode(data)
      return ['srt','vtt'].includes(ext)?transcript(str):str
    }
    if(ext!=='pdf'&&!sound.includes(ext))throw new Problem('Пришлите PDF, DOCX, PPTX, TXT, фотографию или аудио.')
    const dir=await mkdtemp(join(tmpdir(),'mnemo-'))
    const file=join(dir,'lecture.'+ext)
    try{
      await writeFile(file,data,{mode:0o600})
      if(sound.includes(ext)){
        const py=process.env.MNEMO_PYTHON||'python3'
        const script='from faster_whisper import WhisperModel; import sys; print(" ".join(x.text for x in WhisperModel("base",device="cpu",compute_type="int8").transcribe(sys.argv[1],language="ru",vad_filter=True)[0]))'
        try{return (await run(py,['-c',script,file],{timeout:1800000,maxBuffer:2000000})).stdout}
        catch{throw new Problem('Расшифровка на сервере недоступна. Загрузите аудио в приложении, там работает Whisper.')}
      }
      const out=await run('pdftotext',['-enc','UTF-8',file,'-'],{timeout:30000,maxBuffer:2000000})
      const pages=out.stdout.split('\f')
      if(!pages.at(-1).trim())pages.pop()
      if(pages.filter(p=>p.trim().length<10).length>30)throw new Problem('В документе больше 30 сканов. Разделите PDF или откройте его в приложении.')
      for(let i=0;i<pages.length;i++){
        if(pages[i].trim().length>=10)continue
        const target=join(dir,'page')
        await run('pdftoppm',['-f',String(i+1),'-l',String(i+1),'-scale-to','1800','-singlefile','-png',file,target],{timeout:30000})
        pages[i]=await recognize(await readFile(target+'.png'))
      }
      return pages.join('\f')
    }finally{await rm(dir,{recursive:true,force:true})}
  }
  try{
    const raw=await text()
    if(!raw.trim())throw new Problem('Не найден текст. Попробуйте более чёткое изображение.')
    if(raw.length>500000)throw new Problem('В файле больше 500 000 символов. Разделите его на части.')
    return raw.split('\f').map((text,i)=>({name:name+(ext==='pdf'?' · стр. '+(i+1):''),text,program:/билет|программ[аы]|вопросы к/i.test(name)}))
  }catch(err){
    if(err instanceof Problem)throw err
    throw new Problem('Не удалось прочитать файл. Попробуйте загрузить его через приложение.')
  }
}
