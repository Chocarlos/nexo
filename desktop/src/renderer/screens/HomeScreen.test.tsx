import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { ConversationSummary } from "../../shared/protocol";
import type { NexoBridgeApi } from "../bridge";
import { useNexoStore } from "../store";
import { useUiStore, DEFAULT_PREFS } from "../uiStore";
import { useComposerBus } from "../components/composerBus";
import { HomeScreen } from "./HomeScreen";
const summary=(id:string):ConversationSummary=>({conversation_id:id,title:"Borrador",project_id:null,primary_working_directory:null,permission_mode:"ask",reasoning_effort:"medium",model_target_id:"auto",runtime_status:"idle",queued_position:null,created_at:"",updated_at:"",archived_at:null});
let sendChat:ReturnType<typeof vi.fn>;
beforeEach(()=>{
 sendChat=vi.fn();
 (window as unknown as {nexo:NexoBridgeApi}).nexo={sendChat,createConversation:vi.fn(),requestView:()=>"view",onEvent:()=>()=>{},onSidecarState:()=>()=>{},setEffort:vi.fn(),setModel:vi.fn(),stagePickedFiles:vi.fn(async()=>[])} as unknown as NexoBridgeApi;
 useNexoStore.setState({sidecarState:"ready",activeConversationId:null,conversationsById:{},conversationOrder:[],toasts:[]});
 const apply=useNexoStore.getState().applyEvent;
 apply({type:"conversation.catalog",conversations:[summary("a")],active_conversation_id:"a"});
 apply({type:"conversation.history",conversation_id:"a",messages:[]});
 useComposerBus.setState({drafts:{},request:null});
 useUiStore.setState({route:"home",history:["home"],historyIndex:0,prefs:{...DEFAULT_PREFS}});
});
afterEach(()=>{cleanup();delete (window as {nexo?:unknown}).nexo;});
it("Inicio ofrece adjuntos y esfuerzo sin crear antes un chat manualmente",async()=>{
 render(<HomeScreen/>);
 fireEvent.click(screen.getByRole("button",{name:"Adjuntar o añadir"}));
 expect(screen.getByRole("menuitem",{name:/Adjuntar archivos/})).toBeTruthy();
 fireEvent.click(screen.getByRole("menuitem",{name:/Adjuntar archivos/}));
 await waitFor(()=>expect((window as unknown as { nexo: NexoBridgeApi }).nexo.stagePickedFiles).toHaveBeenCalled());
 expect(document.getElementById("prompt-home")).toBeTruthy();
 expect(screen.getByRole("button",{name:/Modelo y esfuerzo:/})).toBeTruthy();
});
it("primer envio usa el mismo borrador y navega al chat conservando la identidad",()=>{
 render(<HomeScreen/>);
 fireEvent.change(screen.getByRole("textbox",{name:"Mensaje para Nexo"}),{target:{value:"hola"}});
 fireEvent.click(screen.getByRole("button",{name:"Enviar (Enter)"}));
 expect(sendChat).toHaveBeenCalledWith("a","hola",[]);
 expect(useUiStore.getState().route).toBe("conversation");
});
it("volver desde un historial crea solo un borrador y no reutiliza la conversacion anterior",()=>{
 const create=(window as unknown as {nexo:NexoBridgeApi}).nexo.createConversation;
 useNexoStore.getState().applyEvent({type:"conversation.history",conversation_id:"a",messages:[{role:"user",content:"historial"}]});
 const view=render(<HomeScreen/>);view.rerender(<HomeScreen/>);
 expect(create).toHaveBeenCalledTimes(1);expect(screen.queryByRole("textbox")).toBeNull();
 act(()=>{useNexoStore.getState().applyEvent({type:"conversation.catalog",conversations:[summary("a"),summary("b")],active_conversation_id:"b"});useNexoStore.getState().applyEvent({type:"conversation.history",conversation_id:"b",messages:[]});});
 expect(screen.getByRole("textbox")).toBeTruthy();
});
it("una operacion del borrador no crea otra conversacion y completada deja de pintar progreso",()=>{
 render(<HomeScreen/>);
 act(()=>useNexoStore.getState().applyEvent({type:"runtime.status",conversation_id:"a",operation_id:"tool:folder",status:"running"}));
 expect(screen.getByRole("textbox")).toBeTruthy();
 expect((window as unknown as {nexo:NexoBridgeApi}).nexo.createConversation).not.toHaveBeenCalled();
 act(()=>useNexoStore.getState().applyEvent({type:"attachment.progress",id:"op",operation_id:"op",conversation_id:"a",progress:{item_index:0,item_count:1,name:"image.png",status:"copying"}}));
 expect(document.querySelector('.attachment-operations')).toBeTruthy();
 act(()=>useNexoStore.getState().applyEvent({type:"attachment.staged",id:"op",operation_id:"op",conversation_id:"a",attachments:[]}));
 expect(document.querySelector('.attachment-operations')).toBeNull();
});


it("no crea un borrador durante el aterrizaje transitorio de borrar la activa",()=>{
 useNexoStore.setState({activeConversationId:null});
 render(<HomeScreen/>);
 expect((window as unknown as {nexo:NexoBridgeApi}).nexo.createConversation).not.toHaveBeenCalled();
 expect(screen.queryByRole("textbox")).toBeNull();
});
