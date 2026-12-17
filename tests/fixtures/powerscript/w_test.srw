$PBExportHeader$w_test.srw
$PBExportComments$Derived window exercising super calls and a within control.
forward
global type w_test from w_child
end type
type dw_data from u_dw_data within w_test
end type
end forward

global type w_test from w_child
integer width = 800
dw_data dw_data
end type
global w_test w_test

on w_test.create
  call super::create
  this.dw_data.DataObject = "d_test"
end on

public function integer of_own (integer ai_x);
  return of_base(ai_x)
end function
