VERSION 1.0 CLASS
BEGIN
  MultiUse = -1  'True
END
Attribute VB_Name = "Account"
Option Explicit

Private m_balance As Double

Public Property Get Balance() As Double
    Balance = m_balance
End Property

Public Property Let Balance(ByVal value As Double)
    m_balance = value
End Property

Public Sub Deposit(ByVal amount As Double)
    m_balance = m_balance + amount
End Sub
