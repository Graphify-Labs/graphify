VERSION 5.00
Begin VB.Form MainForm
   Caption         =   "Main"
   Begin VB.CommandButton cmdRun
      Caption         =   "Run"
   End
   Begin VB.TextBox txtInput
      Text            =   ""
   End
End
Attribute VB_Name = "MainForm"
Option Explicit

Private Sub Form_Load()
    Call InitForm
End Sub

Private Sub InitForm()
    txtInput.Text = "Ready"
End Sub

Private Sub cmdRun_Click()
    RunWorker "task"
    Helper.Compute 42
End Sub
