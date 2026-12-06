Attribute VB_Name = "Helper"
Option Explicit

Public Declare Function GetTickCount Lib "kernel32" () As Long
Public Const MAX_ITEMS As Long = 100

Public Sub RunWorker(ByVal jobName As String)
    Dim t As Long
    t = GetTickCount()
    ' Commented out: Call FakeCall
    Compute 10
End Sub

Public Function Compute(ByVal n As Long) As Long
    Compute = n * 2
End Function
