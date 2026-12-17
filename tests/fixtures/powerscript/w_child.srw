$PBExportHeader$w_child.srw
$PBExportComments$Base window: of_init is called from the on-create handler.
forward
global type w_child from w_normal
end type
end forward

global type w_child from w_normal
integer width = 1200
boolean visible = true
end type
global w_child w_child

on w_child.create
  this.of_init()
end on

event of_init();
  MessageBox("child", "init")
end event

public function integer of_base (integer ai_x);
  if ai_x > 0 then
     return ai_x + 1
  end if
  return 0
end function
