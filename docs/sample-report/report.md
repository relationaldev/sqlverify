# sqlverify report

| | |
|---|---|
| source | `mssql://sa@127.0.0.1:14339/AdventureWorks?schema=person,humanresources,production,purchasing,sales` |
| source engine | Microsoft SQL Server 16.0.4325.4, Developer Edition (64-bit); database collation SQL_Latin1_General_CP1_CI_AS, compatibility level 120 |
| target | `postgres://postgres@127.0.0.1:54339/adventureworks?schema=person,humanresources,production,purchasing,sales` |
| target engine | PostgreSQL 17.12 (Debian 17.12-1.pgdg13+1); database collation C |
| run | 2026-12-05 09:41:00 UTC to 2026-12-05 09:41:41 UTC (41.0 s) |
| rows | copied from the source, then verified |
| sqlverify | 0.1.0 |

## Result

Exit code **1**: something differs.

| verdict | views | functions | meaning |
|---|---|---|---|
| DIFFERENT | 7 | 0 | both ran, same number of rows and columns, and a value differs |
| SHAPE | 2 | 0 | both ran, and the number of rows or columns, the column names, or a type that cannot hold the same value differ |
| ERROR ON ONE SIDE | 0 | 0 | one side raised an error where the other returned a result |
| UNDEFINED ON THIS DATA | 0 | 0 | one side's own result changed between runs or plans on the same rows; for a view, the columns that change are set aside and the other columns agree |
| CANNOT TELL | 0 | 0 | nothing to compare: both failed, a time limit was reached, or neither returned a row |
| SAME ON n | 11 | 0 | a view: every row agreed; n rows compared |
| NO DIFFERENCE IN n CALLS | 0 | 0 | a function: none of the n calls made differed (each call is listed below). Not a proof: other arguments may differ |
| left out | 1 | 0 | see below |

Objects that differ (DIFFERENT, SHAPE, ERROR ON ONE SIDE): **9**, of which 7 with a cause named from the cause table. Not decided, counted apart: UNDEFINED ON THIS DATA 0, CANNOT TELL 0. No difference found: 11. Objects SAME with a change of type only (values equal): 0.

## Rows

copied from the source, then verified in 17.6 s. Tables: identical 68. Rows held identically: 759240.

## Objects that differ (9)

### humanresources.vjobcandidate (view): DIFFERENT

13 rows differ (13 on the source only, 13 on the target only).
Cause (from the cause table, `xml-empty-element-null-vs-empty`): an empty XML element: SQL Server's value() gives '', PostgreSQL's xpath(.../text()) NULL. Matched because '' on the source, NULL on the target, and the target reads XML with xpath().
Cause (from the cause table, `port-xpath-below-root`): the migrated XPath starts below the root element, so PostgreSQL selects nothing. Matched because the target's xpath() paths start without '/' and select nothing.

Rows: source 13, target 13; rows on one side only: source 13, target 13; columns that differ: Name.Prefix, Name.Middle, Name.Suffix, Skills, Addr.Type, Addr.Loc.CountryRegion, Addr.Loc.State, Addr.Loc.City, Addr.PostalCode, EMail, WebSite.

| row | column | source | target |
|---|---|---|---|
| 1 | Name.Prefix | '' | NULL |
| 1 | Name.Middle | '' | NULL |
| 1 | Name.Suffix | '' | NULL |
| 1 | Skills | ' I am an experienced and versatile machinist who can ope... | ' I am an experienced and versatile machinist who can ope... |
| 1 | Addr.Type | 'Home' | NULL |
| 1 | Addr.Loc.CountryRegion | 'US ' | NULL |
| 1 | Addr.Loc.State | 'MI ' | NULL |
| 1 | Addr.Loc.City | 'Saginaw' | NULL |
| 1 | Addr.PostalCode | '53900' | NULL |
| 1 | EMail | '[email removed]' | '[email removed]' |
| 1 | WebSite | '' | NULL |
| 2 | Name.Prefix | 'Mr.' | 'Mr.' |
| 2 | Name.Middle | '' | NULL |
| 2 | Name.Suffix | '' | NULL |
| 2 | Skills | '3 years recent experience as a go-cart production line m... | '3 years recent experience as a go-cart production line m... |
| 2 | Addr.Type | 'Home' | NULL |
| 2 | Addr.Loc.CountryRegion | 'US ' | NULL |
| 2 | Addr.Loc.State | 'FL ' | NULL |
| 2 | Addr.Loc.City | 'Orlando' | NULL |
| 2 | Addr.PostalCode | '37811' | NULL |
| 2 | EMail | '[email removed]' | '[email removed]' |
| 2 | WebSite | 'http://www.Wingtiptoys.com' | 'http://www.Wingtiptoys.com' |
| 3 | Name.Prefix | 'Mr.' | 'Mr.' |
| 3 | Name.Middle | '' | NULL |
| 3 | Name.Suffix | '' | NULL |
| 3 | Skills | ' Expert in C# and Visual Basic 6.0. 7 years experience i... | ' Expert in C# and Visual Basic 6.0. 7 years experience i... |
| 3 | Addr.Type | 'Home' | NULL |
| 3 | Addr.Loc.CountryRegion | 'US ' | NULL |
| 3 | Addr.Loc.State | 'WA ' | NULL |
| 3 | Addr.Loc.City | 'Issaquah' | NULL |
| 3 | Addr.PostalCode | '89027' | NULL |
| 3 | EMail | '[email removed]' | '[email removed]' |
| 3 | WebSite | 'http://www.TreyResearch.net' | 'http://www.TreyResearch.net' |

### humanresources.vjobcandidateeducation (view): DIFFERENT

16 rows differ (16 on the source only, 16 on the target only).
Cause (from the cause table, `xml-empty-element-null-vs-empty`): an empty XML element: SQL Server's value() gives '', PostgreSQL's xpath(.../text()) NULL. Matched because '' on the source, NULL on the target, and the target reads XML with xpath().

Rows: source 16, target 16; rows on one side only: source 16, target 16; columns that differ: Edu.Level, Edu.StartDate, Edu.EndDate, Edu.Degree, Edu.Major, Edu.Minor, Edu.GPA, Edu.GPAScale, Edu.School, Edu.Loc.CountryRegion, Edu.Loc.State, Edu.Loc.City.

| row | column | source | target |
|---|---|---|---|
| 1 | Edu.Level | 'Bachelor' | NULL |
| 1 | Edu.StartDate | 1990-09-15 00:00:00 | NULL |
| 1 | Edu.EndDate | 1994-05-10 00:00:00 | NULL |
| 1 | Edu.Degree | 'Bachelor of Science' | NULL |
| 1 | Edu.Major | 'Mechanical Engineering' | NULL |
| 1 | Edu.Minor | '' | NULL |
| 1 | Edu.GPA | '3.2' | NULL |
| 1 | Edu.GPAScale | '4' | NULL |
| 1 | Edu.School | 'Midwest State University' | NULL |
| 1 | Edu.Loc.CountryRegion | 'US ' | NULL |
| 1 | Edu.Loc.State | 'IA ' | NULL |
| 1 | Edu.Loc.City | 'Ames' | NULL |
| 2 | Edu.Level | 'Bachelor' | NULL |
| 2 | Edu.StartDate | 1993-09-04 00:00:00 | NULL |
| 2 | Edu.EndDate | 1997-06-03 00:00:00 | NULL |
| 2 | Edu.Degree | 'Bachelor of Science' | NULL |
| 2 | Edu.Major | 'Industrial Engineering' | NULL |
| 2 | Edu.Minor | '' | NULL |
| 2 | Edu.GPA | '3.4' | NULL |
| 2 | Edu.GPAScale | '4' | NULL |
| 2 | Edu.School | 'Everglades State College' | NULL |
| 2 | Edu.Loc.CountryRegion | 'US ' | NULL |
| 2 | Edu.Loc.State | 'FL ' | NULL |
| 2 | Edu.Loc.City | 'Tampa Bay' | NULL |
| 3 | Edu.Level | 'High School' | NULL |
| 3 | Edu.StartDate | 1989-08-27 00:00:00 | NULL |
| 3 | Edu.EndDate | 1993-06-12 00:00:00 | NULL |
| 3 | Edu.Degree | 'Diploma' | NULL |
| 3 | Edu.Major | '' | NULL |
| 3 | Edu.Minor | '' | NULL |
| 3 | Edu.GPA | '3.8' | NULL |
| 3 | Edu.GPAScale | '4' | NULL |
| 3 | Edu.School | 'Evergreen High School' | NULL |
| 3 | Edu.Loc.CountryRegion | 'US ' | NULL |
| 3 | Edu.Loc.State | 'FL ' | NULL |
| 3 | Edu.Loc.City | 'Orlando' | NULL |

### humanresources.vjobcandidateemployment (view): DIFFERENT

6 rows differ (6 on the source only, 6 on the target only).
Cause (from the cause table, `port-parallel-unnest`): several UNNEST(xpath(...)) in one select list are paired by position. Matched because the target has several UNNEST(xpath(...)) in one select list.

Rows: source 30, target 30; rows on one side only: source 6, target 6; columns that differ: -.
- only source: JobCandidateID=5, Emp.StartDate=1990-06-10 00:00:00, Emp.EndDate=1992-03-31 00:00:00, Emp.OrgName='Café Plus', Emp.JobTitle='Ingénieur commercial', Emp.Responsibility='Vente de produits aux supe..., Emp.FunctionCategory='Ventes', Emp.IndustryCategory='Agro-alimentaire', Emp.Loc.CountryRegion='France', Emp.Loc.State='Bouches-du-Rhône', Emp.Loc.City='Aix-en-Provence'
- only source: JobCandidateID=5, Emp.StartDate=1992-03-15 00:00:00, Emp.EndDate=1998-03-31 00:00:00, Emp.OrgName='Producteurs Associés', Emp.JobTitle='Ingénieur commercial senior', Emp.Responsibility='Vente de produits aux déta..., Emp.FunctionCategory='Ventes', Emp.IndustryCategory='Agro-alimentaire', Emp.Loc.CountryRegion='France', Emp.Loc.State='Bouches-du-Rhône', Emp.Loc.City='Aubagne'
- only source: JobCandidateID=5, Emp.StartDate=1998-03-31 00:00:00, Emp.EndDate=NULL, Emp.OrgName='Importations Internationales', Emp.JobTitle='Directeur commercial', Emp.Responsibility='Gestion d'une équipe de ve..., Emp.FunctionCategory='Ventes', Emp.IndustryCategory='Import/Export', Emp.Loc.CountryRegion='France', Emp.Loc.State='Bouches-du-Rhône', Emp.Loc.City='Martigues'
- only target: JobCandidateID=5, Emp.StartDate=1990-06-10 00:00:00, Emp.EndDate=NULL, Emp.OrgName='Café Plus', Emp.JobTitle='Ingénieur commercial', Emp.Responsibility='Vente de produits aux supe..., Emp.FunctionCategory='Ventes', Emp.IndustryCategory='Agro-alimentaire', Emp.Loc.CountryRegion='France', Emp.Loc.State='Bouches-du-Rhône', Emp.Loc.City='Aix-en-Provence'
- only target: JobCandidateID=5, Emp.StartDate=1992-03-15 00:00:00, Emp.EndDate=1992-03-31 00:00:00, Emp.OrgName='Producteurs Associés', Emp.JobTitle='Ingénieur commercial senior', Emp.Responsibility='Vente de produits aux déta..., Emp.FunctionCategory='Ventes', Emp.IndustryCategory='Agro-alimentaire', Emp.Loc.CountryRegion='France', Emp.Loc.State='Bouches-du-Rhône', Emp.Loc.City='Aubagne'
- only target: JobCandidateID=5, Emp.StartDate=1998-03-31 00:00:00, Emp.EndDate=1998-03-31 00:00:00, Emp.OrgName='Importations Internationales', Emp.JobTitle='Directeur commercial', Emp.Responsibility='Gestion d'une équipe de ve..., Emp.FunctionCategory='Ventes', Emp.IndustryCategory='Import/Export', Emp.Loc.CountryRegion='France', Emp.Loc.State='Bouches-du-Rhône', Emp.Loc.City='Martigues'

### production.vproductmodelcatalogdescription (view): DIFFERENT

6 rows differ (6 on the source only, 6 on the target only).
Cause (from the cause table, `xml-mixed-content-string-value`): mixed content: SQL Server's value() returns the string value, PostgreSQL's xpath(.../text()) the first own text node. Matched because the target's text is a part of the source's, and the target reads XML with xpath().

Rows: source 6, target 6; rows on one side only: source 6, target 6; columns that differ: Saddle, Pedal, BikeFrame.

| row | column | source | target |
|---|---|---|---|
| 1 | Saddle | 'Anatomic design and made from durable leather for a full... | ' and made from durable leather for a full-day of riding ... |
| 1 | Pedal | 'Top-of-the-line clipless pedals with adjustable tension.' | ' clipless pedals with adjustable tension.' |
| 1 | BikeFrame | 'Each frame is hand-crafted in our Bothell facility to th... | 'Each frame is hand-crafted in our Bothell facility to th... |
| 2 | Saddle | 'Made from synthetic leather and features gel padding for... | 'Made from synthetic leather and features gel padding for... |
| 2 | Pedal | 'Expanded platform so you can ride in any shoes; great fo... | ' so you can ride in any shoes; great for all-around ridi... |
| 2 | BikeFrame | 'Our best value frame utilizing the same, ground-breaking... | 'Our best value frame utilizing the same, ground-breaking... |
| 3 | Saddle | 'Lightweight  kevlar racing saddle.' | ' kevlar racing saddle.' |
| 3 | Pedal | 'Top-of-the-line clipless pedals with adjustable tension.' | ' clipless pedals with adjustable tension.' |
| 3 | BikeFrame | 'Our lightest and best quality  aluminum frame made from ... | ' aluminum frame made from the newest alloy; 			it is wel... |

### sales.vpersondemographics (view): DIFFERENT

19972 rows differ (19972 on the source only, 19972 on the target only).
Cause (from the cause table, `port-xpath-below-root`): the migrated XPath starts below the root element, so PostgreSQL selects nothing. Matched because the target's xpath() paths start without '/' and select nothing.

Rows: source 19972, target 19972; rows on one side only: source 19972, target 19972; columns that differ: TotalPurchaseYTD, DateFirstPurchase, BirthDate, MaritalStatus, YearlyIncome, Gender, TotalChildren, NumberChildrenAtHome, Education, Occupation, HomeOwnerFlag, NumberCarsOwned.

| row | column | source | target |
|---|---|---|---|
| 1 | TotalPurchaseYTD | 0 | NULL |
| 1 | DateFirstPurchase | NULL | NULL |
| 1 | BirthDate | NULL | NULL |
| 1 | MaritalStatus | NULL | NULL |
| 1 | YearlyIncome | NULL | NULL |
| 1 | Gender | NULL | NULL |
| 1 | TotalChildren | NULL | NULL |
| 1 | NumberChildrenAtHome | NULL | NULL |
| 1 | Education | NULL | NULL |
| 1 | Occupation | NULL | NULL |
| 1 | HomeOwnerFlag | NULL | NULL |
| 1 | NumberCarsOwned | NULL | NULL |
| 2 | TotalPurchaseYTD | 0 | NULL |
| 2 | DateFirstPurchase | NULL | NULL |
| 2 | BirthDate | NULL | NULL |
| 2 | MaritalStatus | NULL | NULL |
| 2 | YearlyIncome | NULL | NULL |
| 2 | Gender | NULL | NULL |
| 2 | TotalChildren | NULL | NULL |
| 2 | NumberChildrenAtHome | NULL | NULL |
| 2 | Education | NULL | NULL |
| 2 | Occupation | NULL | NULL |
| 2 | HomeOwnerFlag | NULL | NULL |
| 2 | NumberCarsOwned | NULL | NULL |
| 3 | TotalPurchaseYTD | 0 | NULL |
| 3 | DateFirstPurchase | NULL | NULL |
| 3 | BirthDate | NULL | NULL |
| 3 | MaritalStatus | NULL | NULL |
| 3 | YearlyIncome | NULL | NULL |
| 3 | Gender | NULL | NULL |
| 3 | TotalChildren | NULL | NULL |
| 3 | NumberChildrenAtHome | NULL | NULL |
| 3 | Education | NULL | NULL |
| 3 | Occupation | NULL | NULL |
| 3 | HomeOwnerFlag | NULL | NULL |
| 3 | NumberCarsOwned | NULL | NULL |

### sales.vsalespersonsalesbyfiscalyears (view): DIFFERENT

14 rows differ (14 on the source only, 14 on the target only).
No cause named.

Rows: source 14, target 14; rows on one side only: source 14, target 14; columns that differ: FullName, 2002, 2003, 2004.

| row | column | source | target |
|---|---|---|---|
| 1 | FullName | 'Michael G Blythe' | 'Michael G Blythe' |
| 1 | 2002 | NULL | 2399593.1525 |
| 1 | 2003 | NULL | 3765459.2009 |
| 1 | 2004 | NULL | 3065087.7284 |
| 2 | FullName | 'Linda C Mitchell' | 'Linda C Mitchell' |
| 2 | 2002 | NULL | 3013884.3922 |
| 2 | 2003 | NULL | 4064078.2392 |
| 2 | 2004 | NULL | 3283568.8466 |
| 3 | FullName | 'Jillian  Carson' | 'Jillian Carson' |
| 3 | 2002 | NULL | 3496243.8214 |
| 3 | 2003 | NULL | 3940665.1897 |
| 3 | 2004 | NULL | 2582198.9729 |

### sales.vstorewithdemographics (view): DIFFERENT

100 rows differ (100 on the source only, 100 on the target only).
Cause (from the cause table, `xml-text-keeps-escaping`): PostgreSQL's xpath(.../text()) cast to varchar keeps XML escaping. Matched because the target's text is the source's with XML escaping kept.
Cause (from the cause table, `port-parallel-unnest`): several UNNEST(xpath(...)) in one select list are paired by position. Matched because the target has several UNNEST(xpath(...)) in one select list.

Rows: source 701, target 701; rows on one side only: source 100, target 100; columns that differ: BankName.

| row | column | source | target |
|---|---|---|---|
| 1 | BankName | 'Primary Bank & Reserve' | 'Primary Bank &amp; Reserve' |
| 2 | BankName | 'Primary Bank & Reserve' | 'Primary Bank &amp; Reserve' |
| 3 | BankName | 'Primary Bank & Reserve' | 'Primary Bank &amp; Reserve' |

### person.vadditionalcontactinfo (view): SHAPE

rows: source 10, target 19972; values differ in BusinessEntityID, FirstName, MiddleName, LastName, TelephoneNumber, TelephoneSpecialInstructions, Street, City.
No cause named.

Rows: source 10, target 19972; rows on one side only: source 7, target 19969; columns that differ: BusinessEntityID, FirstName, MiddleName, LastName, TelephoneNumber, TelephoneSpecialInstructions, Street, City, StateProvince, PostalCode, CountryRegion, HomeAddressSpecialInstructions, EMailAddress, EMailSpecialInstructions, EMailTelephoneNumber, rowguid, ModifiedDate.

| row | column | source | target |
|---|---|---|---|
| 1 | BusinessEntityID | 291 | 20777 |
| 1 | FirstName | 'Gustavo' | 'Crystal' |
| 1 | MiddleName | NULL | NULL |
| 1 | LastName | 'Achong' | 'Hu' |
| 1 | TelephoneNumber | '425-555-1112' | NULL |
| 1 | TelephoneSpecialInstructions | 'Call only after 5:00 p.m.' | NULL |
| 1 | Street | '123 Oak' | NULL |
| 1 | City | 'Seattle' | NULL |
| 1 | StateProvince | 'WA' | NULL |
| 1 | PostalCode | '98001' | NULL |
| 1 | CountryRegion | 'USA' | NULL |
| 1 | HomeAddressSpecialInstructions | 'If correspondence to the primary address fails, try this... | NULL |
| 1 | EMailAddress | '[email removed]' | NULL |
| 1 | EMailSpecialInstructions | 'For urgent issues, do not send e-mail. Instead use this ... | NULL |
| 1 | EMailTelephoneNumber | '425-555-1111' | NULL |
| 1 | rowguid | 'd4c132d3-fcb5-4231-9dd5-888a54bec693' | '1773c8f3-2cc7-4826-a7f5-30d3f36543cd' |
| 1 | ModifiedDate | 2015-04-15 16:33:33.06 | 2013-10-16 00:00:00 |
| 2 | BusinessEntityID | 293 | 20776 |
| 2 | FirstName | 'Catherine' | 'Crystal' |
| 2 | MiddleName | 'R.' | NULL |
| 2 | LastName | 'Abel' | 'Zheng' |
| 2 | TelephoneNumber | '206-555-2222' | NULL |
| 2 | TelephoneSpecialInstructions | 'On weekends, contact the manager at this number.' | NULL |
| 2 | Street | 'P.O Box 5' | NULL |
| 2 | City | 'Edmonds' | NULL |
| 2 | StateProvince | 'WA' | NULL |
| 2 | PostalCode | '98431' | NULL |
| 2 | CountryRegion | 'USA' | NULL |
| 2 | HomeAddressSpecialInstructions | 'This is an alternative address for billing only.' | NULL |
| 2 | EMailAddress | '[email removed]' | NULL |
| 2 | EMailSpecialInstructions | 'Do not send e-mail for urgent issues. Use telephone inst... | NULL |
| 2 | EMailTelephoneNumber | NULL | NULL |
| 2 | rowguid | 'd54e0552-c226-4c22-af3b-762ca854cdd3' | '386e35e8-97b3-43e4-9b5f-9594c2ff5cea' |
| 2 | ModifiedDate | 2015-04-15 16:33:33.077 | 2014-01-14 00:00:00 |
| 3 | BusinessEntityID | 295 | 20775 |
| 3 | FirstName | 'Kim' | 'Crystal' |
| 3 | MiddleName | NULL | 'S' |
| 3 | LastName | 'Abercrombie' | 'He' |
| 3 | TelephoneNumber | '605-555-9877' | NULL |
| 3 | TelephoneSpecialInstructions | NULL | NULL |
| 3 | Street | '990 5th Avenue' | NULL |
| 3 | City | 'Redmond' | NULL |
| 3 | StateProvince | 'WA' | NULL |
| 3 | PostalCode | '98052' | NULL |
| 3 | CountryRegion | 'USA' | NULL |
| 3 | HomeAddressSpecialInstructions | 'Use this address for billing only.' | NULL |
| 3 | EMailAddress | '[email removed]' | NULL |
| 3 | EMailSpecialInstructions | 'Do not send e-mails for urgent issues. Use telephone ins... | NULL |
| 3 | EMailTelephoneNumber | NULL | NULL |
| 3 | rowguid | 'f7cbdb48-0b44-470e-9f37-7060446fbfb9' | 'cd0b82d0-3409-4497-a65f-a68e75ee26cb' |
| 3 | ModifiedDate | 2015-04-15 16:33:33.077 | 2014-03-12 00:00:00 |

### production.vproductmodelinstructions (view): SHAPE

rows: source 131, target 0; values differ in ProductModelID, Name, Instructions, LocationID, SetupHours, MachineHours, LaborHours, LotSize.
Cause (from the cause table, `port-xml-fragment-namespace`): XML fragments re-queried as if they carried no namespace declaration. Matched because the target queries XML fragments with unprefixed paths and selects nothing.

Rows: source 131, target 0; rows on one side only: source 131, target 0; columns that differ: ProductModelID, Name, Instructions, LocationID, SetupHours, MachineHours, LaborHours, LotSize, Step, rowguid, ModifiedDate.
- only source: ProductModelID=10, Name='LL Touring Frame', Instructions='                 Adventure..., LocationID=10, SetupHours=0.1, MachineHours=2, LaborHours=2, LotSize=100, Step='Remove the frame from the ..., rowguid='66c63844-2a24-473c-96d5-d3..., ModifiedDate=2015-04-15 16:34:28.98
- only source: ProductModelID=10, Name='LL Touring Frame', Instructions='                 Adventure..., LocationID=10, SetupHours=0.1, MachineHours=2, LaborHours=2, LotSize=100, Step='                         A..., rowguid='66c63844-2a24-473c-96d5-d3..., ModifiedDate=2015-04-15 16:34:28.98
- only source: ProductModelID=10, Name='LL Touring Frame', Instructions='                 Adventure..., LocationID=10, SetupHours=0.1, MachineHours=2, LaborHours=2, LotSize=100, Step='                         I..., rowguid='66c63844-2a24-473c-96d5-d3..., ModifiedDate=2015-04-15 16:34:28.98

## Objects undefined on this data or that cannot be told (0)

## Objects with no difference found (11)

| object | kind | verdict | note |
|---|---|---|---|
| humanresources.vemployee | view | SAME ON 290 |  |
| humanresources.vemployeedepartment | view | SAME ON 290 |  |
| humanresources.vemployeedepartmenthistory | view | SAME ON 296 |  |
| person.vstateprovincecountryregion | view | SAME ON 181 |  |
| production.vproductanddescription | view | SAME ON 1764 |  |
| purchasing.vvendorwithaddresses | view | SAME ON 104 |  |
| purchasing.vvendorwithcontacts | view | SAME ON 156 |  |
| sales.vindividualcustomer | view | SAME ON 18508 |  |
| sales.vsalesperson | view | SAME ON 17 |  |
| sales.vstorewithaddresses | view | SAME ON 712 |  |
| sales.vstorewithcontacts | view | SAME ON 753 |  |

## Left out (1)

| object | kind | reason |
|---|---|---|
| sales.vsalespersonsalesbyfiscalyearsdata | view | only on the target |
