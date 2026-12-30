BIKASH AGARWAL - VOICE LR SOFTWARE
SSG Softech Solution

LAPTOP PAR CHALANE KE STEPS (Windows)
1. Python 3.11+ install karein (python.org) - "Add Python to PATH" zaroor tick karein.
2. ZIP extract karein, run.bat par double-click karein. Pehli baar internet chahiye (2-5 minute).
3. Notepad khulega: GEMINI_API_KEY daalein, save karein. Browser mein http://localhost:8501 khulega.
4. "Shortcut to Desktop.bat" se desktop par icon ban jaata hai. Uske baad folder ko kahin aur na hatayein.

PEHLI BAAR YE ZAROOR KAREIN (Company Details page)
- "Pehla LR number": aapki LR book abhi jahan chal rahi hai wahan se. Khaali chhoda to 001 se.
- "Pehla bill number": 17 rakha hai, kyunki aakhri bill 016/26-27 tha.
- Digital signature aur rubber stamp ki saaf photo (safed kaagaz par) upload karein. LR aur bill dono par lagenge.

NAYA LR
- Bolkar ya likhkar: "Adhunik Construction ko Siliguri se Gangtok, truck SK08D0896, 320 bag cement, rate 80 rupaye bag"
- Rate "Per Bag" ho to Freight = bag x rate apne aap. Per MT / Per KG / Fixed bhi hai.
- Hamali, Risk, Statistical, DD, Collection alag khane mein. Total aur Balance apne aap.
- 1 copy ya 3 copy (Original / Duplicate / Triplicate) - sahi khane par tick apne aap.

TRUCK REPORT
- Truck number chunein: us truck mein loaded saari LR ka maal, kul bag, weight, freight.
- Ek din ki loading, apni dates ya sab. PDF, Excel, Print. Driver ko dena ho to freight chhupa sakte hain.
- SK02D/0566, SK02D0566, sk 02 d 0566 - teeno ek hi truck maane jaate hain.

KHARCHA / PAYMENT AUR PROFIT
- "Kharcha / Payment" page: diesel (litre x rate), driver / staff salary, toll, khuraki, repair waghera. Truck aur trip chun sakte hain.
- Payment: Bill chunein ya LR chunein, baaki rakam apne aap dikhti hai. LR mein likha Advance dobara na bharein, wo pehle se gina jaata hai.
- Truck Report: kab, kahan se kahan gaya, payment, kharcha, profit. "Dashboard / Hisab" page mein saari reports:
  Dashboard, Monthly Profit & Loss, Trip-wise, Party Payment, Driver Advance, EMI / Loan, Kharcha, Cash Book (PDF + Excel).
- Driver Advance: "Kharcha / Payment" page par likhein. Advance khud kharcha nahi hai. Driver hisab de to kharche mein "Kaise" = "Driver ke advance se" chunein.
- EMI: "Dashboard / Hisab > EMI / Loan" mein gaadi ka loan ek baar jodein, phir har mahine wahin "EMI bhari" likhein. Kharcha page par dobara na likhein.
- "Meri Gaadiyan": apni saari gaadiyan aur driver ek baar jodein, sab Dashboard par dikhengi.
- 'Paid' LR ki rakam apne aap mili hui gini jaati hai.
- LR sirf LR number + truck number se bhi save hoti hai.
- Har list mein line ke aakhir mein "Edit" aur "Delete" button hai. Delete ek click mein hota hai. Galti ho to usi page par "Wapas laayein" dabayein (page badalne se pehle).
- Backup page ki Excel mein LR, Bill aur poora hisab aata hai. Wapas laane ke liye .json file rakhein.
- Profit = Bhada (GST ke bina) - Kharcha. Trip ka kharcha trip ki date mein gina jaata hai.

TRIP REGISTER (haath wale register jaisi report)
- "Trip Register" page: Date, Advance, From, To, Diesel, Expenses, Detention, Motor Parts, Total Fare. PDF, Excel, Print.
- LR se bani trip apne aap aati hai. Jiski LR nahi hai, wo trip isi page par likhein. Badalne / hatane ke liye list mein click karein.
- Diesel / kharcha ek hi jagah likhein: ya to Trip Register mein, ya "Kharcha / Payment" mein. Dono jagah likha to do baar ginega.
- Upar ka naam (JAI BABA KI) Company Details se badalta hai.

BILL (Tax Invoice)
- Kai LR ka ek bill: pehli LR chunein, phir baaki LR jodein. Ek jaisa maal + rate ek hi line banta hai (CEMENT 960 BAG @80).
- Truck number, dates aur Remarks apne aap bharte hain.
- GST 18%: doosre state ki party par IGST, West Bengal ki party par CGST + SGST. RCM 5% aur Non GST bhi hai.
- Bill number har 1 April se 001 se shuru hota hai (001/27-28).

BAAKI
- Saved LR, Saved Bills, Parties, LR Register, Password.
- Reports (sab PDF + Excel): LR, Invoice, Truck-wise, Consignor / Consignee Ledger, Party-wise baaki, Profit & Loss, Kharcha, Payment.
- Data lr.db file mein rehta hai. Is file ki copy hi backup hai.
- Internet sirf voice/AI ke liye chahiye. Form, save, PDF aur report bina internet ke chalte hain.
- Online chalane ke liye SUPABASE_SETUP.txt padhein (iske bina online par data mit jaata hai).

UPDATE KARTE WAQT
- Sirf app.py badlein. lr.db, .streamlit\secrets.toml, signature.png aur stamp.png ko na chhedein.
