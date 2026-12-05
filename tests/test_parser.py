import sys
import os

# Add project root directory to sys.path so we can import app
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from app import parse_sms

def run_tests():
    # Test 1: The provided example
    test1 = "Rs.450 debited from A/C XXXX via UPI to Swiggy"
    res1 = parse_sms(test1)
    print("Test 1 Result:", res1)
    assert res1["amount"] == 450.0
    assert res1["merchant"] == "Swiggy"
    assert res1["category"] == "Food"
    assert res1["payment_mode"] == "UPI"

    # Test 2: Another format with INR
    test2 = "INR 1,200.50 spent at Amazon on 12-Mar via Card."
    res2 = parse_sms(test2)
    print("Test 2 Result:", res2)
    assert res2["amount"] == 1200.50
    assert res2["merchant"] == "Amazon"
    assert res2["category"] == "Shopping"
    assert res2["payment_mode"] == "Card"

    # Test 3: Unknown merchant
    test3 = "₹ 50.00 to Local Grocery Store via UPI"
    res3 = parse_sms(test3)
    print("Test 3 Result:", res3)
    assert res3["amount"] == 50.0
    assert res3["merchant"] == "Local Grocery Store"
    assert res3["category"] == "Others"
    assert res3["payment_mode"] == "UPI"
    assert res3["tx_type"] == "debit"

    # Test 4: Credit SMS detection
    test4 = "INR 45,000 credited to A/C XX1234 from Acme Corp via NEFT"
    res4 = parse_sms(test4)
    print("Test 4 Result:", res4)
    assert res4["tx_type"] == "credit"
    assert res4["amount"] == 45000.0
    assert res4["counterparty"] == "Acme Corp"
    assert res4["account_ref"] == "A/C XX1234"
    assert res4["payment_mode"] == "NetBanking"

    # Test 5: HDFC UPI with VPA & Balance
    test5 = "Rs. 1,250.00 debited from a/c **1234 on 05-12-26 to VPA zomato@okhdfcbank (UPI Ref No 412345678901). Avl Bal Rs. 99,999.00"
    res5 = parse_sms(test5)
    assert res5["tx_type"] == "debit"
    assert res5["amount"] == 1250.0
    assert res5["counterparty"] == "zomato@okhdfcbank"
    assert res5["category"] == "Food"
    assert res5["payment_mode"] == "UPI"

    # Test 6: SBI UPI without Rs/INR prefix
    test6 = "Dear UPI user A/C X1234 debited by 450.0 on date 05Dec26 trf to ZOMATO Refno 412345678901."
    res6 = parse_sms(test6)
    assert res6["tx_type"] == "debit"
    assert res6["amount"] == 450.0
    assert res6["counterparty"] == "ZOMATO"
    assert res6["category"] == "Food"
    assert res6["payment_mode"] == "UPI"

    # Test 7: ICICI format with "; MERCHANT credited."
    test7 = "ICICI Bank Acct XX123 debited for Rs 890.00 on 05-Dec-26; UBER INDIA credited. UPI:412345678901."
    res7 = parse_sms(test7)
    assert res7["tx_type"] == "debit"
    assert res7["amount"] == 890.0
    assert res7["counterparty"] == "UBER INDIA"
    assert res7["account_ref"] == "Acct XX123"
    assert res7["category"] == "Travel"
    assert res7["payment_mode"] == "UPI"

    # Test 8: Salary ACH credit with Avl Bal
    test8 = "Your A/C XX9012 is credited with INR 65,000.00 on 05-Dec-26 by ACH-SALARY-ACME. Avl Bal INR 1,20,000.00"
    res8 = parse_sms(test8)
    assert res8["tx_type"] == "credit"
    assert res8["amount"] == 65000.0
    assert res8["counterparty"] == "ACH-SALARY-ACME"
    assert res8["category"] == "Salary"

    # Test 9: OTP alerts must NOT log fake transactions
    test9 = "482910 is your OTP for transaction of Rs. 450.00 at Swiggy. Do not share OTP with anyone."
    res9 = parse_sms(test9)
    assert res9["amount"] == 0.0

    print("ALL TESTS PASSED!")

if __name__ == "__main__":
    run_tests()
