export function displayAmount(value: unknown, unit: string): unknown
export function canRetry(item: any, plan: any, id: string): boolean
export function canApplyResponse(a: {user:string;conversation:string;task:string;generation:number}, b: {user:string;conversation:string;task:string;generation:number}): boolean
export function applyOwnedResult(owner: any, current: any, conversations: any[], conversation: any, turn: any, result: any): boolean
