export function displayAmount(value,unit){
 if(value==null||unit!=='minor')return value
 const text=String(value);if(!/^-?\d+(\.\d+)?$/.test(text))return value
 const negative=text.startsWith('-');const [whole,frac='']=text.replace('-','').split('.')
 let cents=BigInt(whole);if(frac&&Number(frac[0])>=5)cents+=1n
 const result=`${cents/100n}.${String(cents%100n).padStart(2,'0')}`
 return negative&&cents!==0n?'-'+result:result
}
export function canRetry(item,plan,id){const p=plan?.items?.find(x=>x.item_id===id);return !!p&&p.depends_on.length===0&&item.scope_ids.length===1&&item.scope_ids[0]==='subject'&&['failed','timeout','budget_exhausted'].includes(item.status)}
export function canApplyResponse(a,b){return a.user===b.user&&a.conversation===b.conversation&&a.task===b.task&&a.generation===b.generation}
export function applyOwnedResult(owner,current,conversations,conversation,turn,result){
 if(owner.user!==current.user||owner.authGeneration!==current.authGeneration||owner.operation!==current.operation||!conversation||!conversations.includes(conversation)||!conversation.turns.includes(turn)||turn.result.task_id!==owner.task||result.task_id!==owner.task)return false
 turn.result=result
 return true
}
