import type { SessionMessage, TranscriptChunk } from "@/types";
export interface SessionTranscriptResult {
  header: Extract<TranscriptChunk,{type:"header"}>|null;
  messages: SessionMessage[];
  isStreaming:boolean;progress:{loaded:number;total:number|null};
  isLoading:boolean;isError:boolean;error:unknown;refetch:()=>Promise<unknown>;
}
export function clearSessionImageCache(){}
export function useSessionImage(){return {data:undefined,isLoading:false,isError:false,error:null};}
export function useBlockContent(){return {data:undefined,isLoading:false,isError:false,error:null};}
