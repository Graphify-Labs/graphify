VERSION 1.0 CLASS
BEGIN
  MultiUse = -1
END
Attribute VB_Name = "Customer"
Attribute VB_GlobalNameSpace = False
Option Explicit

Private m_Name As String

Public Property Get Name() As String
    Name = m_Name
End Property

Public Property Let Name(ByVal value As String)
    m_Name = value
End Property

Public Property Set Owner(ByVal value As Object)
    Set m_Owner = value
End Property
