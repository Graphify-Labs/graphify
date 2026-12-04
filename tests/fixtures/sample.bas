Attribute VB_Name = "Utilities"
Option Explicit

Public Counter As Long
Public Declare Function GetTickCount Lib "kernel32" () As Long

Public Sub StartWork()
    Call PrepareWork()
    FinishWork Counter
End Sub

Private Sub PrepareWork()
    Counter = 1
End Sub

Private Function FinishWork(ByVal value As Long) As Long
    FinishWork = value
End Function
