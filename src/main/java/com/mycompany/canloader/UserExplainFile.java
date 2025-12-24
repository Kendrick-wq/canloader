package com.mycompany.canloader;

import java.io.BufferedReader;
import java.io.File;
import java.io.FileNotFoundException;
import java.io.FileReader;
import java.io.IOException;

/*
 * 解析文件
 */
public class UserExplainFile implements UserConfig
{
	public static UserFileData[] flash_Data = null;
	public static int CurSecNum = 0xffffff;
	public static int Flash_SectionNum = 0;
	public static int FLASH_DATA_BUT_SIZE = 0;	//位数
	
	public static int gFileState = -1;		//读取文件的状态 0：未读取 1:读取成功
	
	public UserExplainFile(int fLASH_DATA_BUT_SIZE)
	{
		flash_Data = new UserFileData[Cost.FLASH_DATA_BUF_SIZE];
		FLASH_DATA_BUT_SIZE = fLASH_DATA_BUT_SIZE;
	}
	
	public static int IsHasFile()
	{
		return gFileState;
	}
	
	public static void InitUserFile()
	{
		for(int i = 0;i < Cost.FLASH_DATA_BUF_LENGTH;i++)
		{
			flash_Data[i] = new UserFileData(Cost.FLASH_DATA_BUF_SIZE);
			
			UserExplainFile.flash_Data[i].StartAddress = 0;
			UserExplainFile.flash_Data[i].SectionDataNum = 0;
			
			for(int k = 0;k < Cost.FLASH_DATA_BUF_SIZE;k++)
			{
				UserExplainFile.flash_Data[i].data[k] = (byte) 0xff;
			}
		}
		
		Flash_SectionNum = 0;
		CurSecNum = 0xffffff;
		gFileState = 0;
		//System.out.println("初始化加载设备");
	}
	
	public static int GetSectionNum()
	{
		return (Flash_SectionNum);
	}
	
	public static UserFileData GetSectionData(int Num)
	{
//		UserFileData temp = new UserFileData(Cost.FLASH_DATA_BUF_SIZE);
//		
//		temp.CRC = 0;
//		temp.SectionDataNum = 0;
//		temp.StartAddress = 0xfffffff;
		
		if(Num >= Cost.FLASH_DATA_BUF_LENGTH)
		{
			
			UserFileData temp = new UserFileData(Cost.FLASH_DATA_BUF_SIZE);
			
			temp.CRC = 0;
			temp.SectionDataNum = 0;
			temp.StartAddress = 0xfffffff;
			
			return(temp);
		}
		
		return (flash_Data[Num]);
	}
	
	public int ReadFile(String pathname)
	{
		int result = -1;
		if(pathname.endsWith(".hex"))
		{
			result = ReadHex(pathname);
		}
		else if(pathname.endsWith(".s19") || pathname.endsWith(".glo"))
		{
			result = ReadS19orGlo(pathname);
		}
		else
		{
			result = -1;		
		}
		
		return result;
	}
	
	public int ReadHex(String pathname)
	{
		File f = new File(pathname);
		String readData = null;
		BufferedReader readbuf;
		FileReader readfile;
		int SectionDataNum = 0;	//数据长度
		int lineType = 0;		/*数据类型*/
		int offset = 0;		/*起始地址*/
		int AddrHighPart = 0;	/*起始地址高位*/
		int temp = 0;			/*临时变量*/
		int i = 0;
		byte[] flashdata = new byte[Cost.FLASH_DATA_BUF_SIZE];/*存储临时一段的数据*/
		int StartAddress = 0;
		int CurSection = 0;
		
		InitUserFile();		//初始化文件
		gFileState = -1;
		
		/*文件允许读写*/
		if(f.exists() && f.canRead())
		{
	
			try 
			{
				readfile = new FileReader(f);
				readbuf = new BufferedReader(readfile);
				
				while((readData = readbuf.readLine()) != null)
				{
					if(readData.isEmpty())continue;
					/*读取数据长度，起始地址，及类型*/
					CurSection++;
					offset = Integer.parseInt(readData.substring(3,7), 16);					
					lineType = Integer.parseInt(readData.substring(7, 9), 16);
					SectionDataNum = Integer.parseInt(readData.substring(1, 3), 16);
					
					if(lineType == INTER_HEX_DATA)/*数据段*/
					{
						
						for(i = 0;i < SectionDataNum;i++)
						{
							flashdata[i] = (byte) Integer.parseInt(readData.substring(9+i*2, 11+i*2), 16);
						}
						StartAddress = AddrHighPart +offset;
						
						if(CurSecNum == 0xffffff)
						{
							CurSecNum = 0;
							flash_Data[CurSecNum].StartAddress = StartAddress;
							flash_Data[CurSecNum].SectionDataNum = SectionDataNum;
							for(i = 0;i < SectionDataNum;i++)
							{
								flash_Data[CurSecNum].data[i] = flashdata[i];
							}	
						}//合并到一起			
						else 
						{
							int bit = FLASH_DATA_BUT_SIZE == 32 ? flash_Data[CurSecNum].SectionDataNum / 2 : 0;
							if((StartAddress + bit == (flash_Data[CurSecNum].StartAddress + flash_Data[CurSecNum].SectionDataNum))
							&& ((SectionDataNum + flash_Data[CurSecNum].SectionDataNum) <= Cost.FLASH_DATA_BUF_SIZE))
							{			
								for(i = 0;i < SectionDataNum;i++)
								{
									flash_Data[CurSecNum].data[flash_Data[CurSecNum].SectionDataNum + i] = flashdata[i];
								}
								flash_Data[CurSecNum].SectionDataNum += SectionDataNum;
							}
							else
							{
								CurSecNum++;
								flash_Data[CurSecNum].StartAddress = StartAddress;
								flash_Data[CurSecNum].SectionDataNum = SectionDataNum;
								for(i = 0;i < SectionDataNum;i++)
								{
									flash_Data[CurSecNum].data[i] = flashdata[i];
								}			
							}
						}
					}
					else if(lineType == INTER_HEX_END)/*文件结束*/
					{
						Flash_SectionNum = CurSecNum + 1;
						for(i = 0;i < Flash_SectionNum;i++)
						{							
							flash_Data[i].CRC =UserExplainFile.CalcDataCrc(flash_Data[i].data, flash_Data[i].SectionDataNum);
//							System.out.println("段号为:"+i+"，起始地址为:"+Integer.toHexString(flash_Data[i].StartAddress)+
//									"，长度为:"+flash_Data[i].SectionDataNum);
						}
						System.err.println("");
					}else if(lineType == 3)/*段地址*/
					{
						temp = Integer.parseInt(readData.substring(9, 13), 16);
					}
					else if(lineType == INTER_HEX_SECTION)/*偏移段地址*/
					{
						temp = Integer.parseInt(readData.substring(9, 13), 16);
						AddrHighPart = temp << 4;
					}
					else if(lineType == INTER_LINE_FLAG)/*偏移段线性地址*/
					{
						temp = Integer.parseInt(readData.substring(9, 13), 16);
						AddrHighPart = temp << 16;
					}
					else if(lineType == INTER_HEX_STARTADDR)
					{
						temp = Integer.parseInt(readData.substring(9,17), 16);
						Log.getInstance().info("Program entry address: 0x" + Integer.toHexString(temp));
					}
					else
					{
						Log.getInstance().error("Unknown identifier: " + lineType + ", at line " + CurSection);
						readbuf.close();
						readfile.close();
						return (-1);
					}
	
				}
				readbuf.close();
				readfile.close();
				
			} 
			catch (FileNotFoundException e) 
			{
				// TODO Auto-generated catch block
				Log.getInstance().error("File not found: " + e.getMessage());
				return(-1);
			} catch (IOException e) {
				// TODO Auto-generated catch block
				Log.getInstance().error("File read error: " + e.getMessage());
				return(-1);
			}
			catch(Exception e)
			{
				Log.getInstance().error("Data conversion error: " + e.getMessage());
				System.out.println("转换异常");
				return(-1);
			}
		
		}
		
		gFileState = 0;	//文件解析完成
		return (0);
	}
	
	
	
	public int ReadS19orGlo(String pathname)
	{
		File f = new File(pathname);
		String readData = null;
		BufferedReader readbuf;
		FileReader readfile;
		
		InitUserFile();	//初始化参数
		gFileState = -1;	//文件解析完成
		if(f.exists() && f.canRead())
		{
			try 
			{
				 readfile = new FileReader(f);
				 readbuf = new BufferedReader(readfile);
				
				while((readData = readbuf.readLine()) != null)
				{									
					if(readData.startsWith("S1"))	//数据域
					{
						Explain_S1(readData);					
					}
					else if(readData.startsWith("S2"))
					{
						Explain_S2(readData);							
					}
					else if(readData.startsWith("S0"))//起始域
					{
						System.out.println("Start to explain the file......");;
					}
					else if(readData.startsWith("S9"))//结束域
					{
						Flash_SectionNum = CurSecNum + 1;
						for(int i = 0;i < Flash_SectionNum;i++)
						{							
							flash_Data[i].CRC =UserExplainFile.CalcDataCrc(flash_Data[i].data, flash_Data[i].SectionDataNum);
						}						
					}
					else
					{
						readbuf.close();
						readfile.close();
						return (-1);
					}												
				}
				
				readbuf.close();
				readfile.close();
			} 
			catch (FileNotFoundException e) {
                            Log.getInstance().error("File not found: " + e.getMessage());
                            return -1;
                        } catch (IOException e) {
                            Log.getInstance().error("Error reading file: " + e.getMessage());
                            return -1;
                        }

		}
		else
		{
			System.out.println("文件不存在或不允许读取");
			return (-1);
		}
		
		gFileState = 0;	//文件解析完成
		return 0;
	}
		
	public void Explain_S1(String data)
	{
		String temp = null;
		byte[] flashdata = new byte[Cost.FLASH_DATA_BUF_SIZE];
		int i = 0;
		int StartNum = 8;
		
		int StartAddress = 0;
		int SectionDataNum = 0;
					
		temp = data.substring(2, 4);
		SectionDataNum = Integer.parseInt(temp, 16) - 3;
		
		temp = data.substring(4,8);	
		StartAddress = Integer.parseInt(temp,16);

		for(i = 0;i < SectionDataNum;i++)
		{
			temp = data.substring(StartNum,StartNum+2);
			StartNum = StartNum + 2;
			flashdata[i] = (byte) (Integer.parseInt(temp,16) & 0xff);
		}
					
		if(CurSecNum == 0xffffff)
		{
			CurSecNum = 0;
			flash_Data[CurSecNum].StartAddress = StartAddress;
			flash_Data[CurSecNum].SectionDataNum = SectionDataNum;
			for(i = 0;i < SectionDataNum;i++)
			{
				flash_Data[CurSecNum].data[i] = flashdata[i];
			}	
		}//合并到一起			
		else 
		{
			if((StartAddress == (flash_Data[CurSecNum].StartAddress + flash_Data[CurSecNum].SectionDataNum))
			&& ((SectionDataNum + flash_Data[CurSecNum].SectionDataNum) <= Cost.FLASH_DATA_BUF_SIZE))
			{			
				for(i = 0;i < SectionDataNum;i++)
				{
					flash_Data[CurSecNum].data[flash_Data[CurSecNum].SectionDataNum + i] = flashdata[i];
				}
				flash_Data[CurSecNum].SectionDataNum += SectionDataNum;
			}
			else
			{
				CurSecNum++;
				flash_Data[CurSecNum].StartAddress = StartAddress;
				flash_Data[CurSecNum].SectionDataNum = SectionDataNum;
				for(i = 0;i < SectionDataNum;i++)
				{
					flash_Data[CurSecNum].data[i] = flashdata[i];
				}			
			}
		}
			
	}
	
	public void Explain_S2(String data)
	{
		String temp = null;
		byte[] flashdata = new byte[Cost.FLASH_DATA_BUF_SIZE];
		int i = 0;
		int StartNum = 10;
		
		int StartAddress = 0;
		int SectionDataNum = 0;
					
		temp = data.substring(2, 4);
		SectionDataNum = Integer.parseInt(temp, 16) - 4;
		
		temp = data.substring(4,10);	
		StartAddress = Integer.parseInt(temp,16);

		for(i = 0;i < SectionDataNum;i++)
		{
			temp = data.substring(StartNum,StartNum+2);
			StartNum = StartNum + 2;
			flashdata[i] = (byte) (Integer.parseInt(temp,16) & 0xff);
		}
					
		if(CurSecNum == 0xffffff)
		{
			CurSecNum = 0;
			flash_Data[CurSecNum].StartAddress = StartAddress;
			flash_Data[CurSecNum].SectionDataNum = SectionDataNum;
			for(i = 0;i < SectionDataNum;i++)
			{
				flash_Data[CurSecNum].data[i] = flashdata[i];
			}	
		}//合并到一起			
		else 
		{
			if((StartAddress == (flash_Data[CurSecNum].StartAddress + flash_Data[CurSecNum].SectionDataNum))
			&& ((SectionDataNum + flash_Data[CurSecNum].SectionDataNum) <= Cost.FLASH_DATA_BUF_SIZE))
			{			
				for(i = 0;i < SectionDataNum;i++)
				{
					flash_Data[CurSecNum].data[flash_Data[CurSecNum].SectionDataNum + i] = flashdata[i];
				}
				flash_Data[CurSecNum].SectionDataNum += SectionDataNum;
			}
			else
			{
				CurSecNum++;
				flash_Data[CurSecNum].StartAddress = StartAddress;
				flash_Data[CurSecNum].SectionDataNum = SectionDataNum;
				for(i = 0;i < SectionDataNum;i++)
				{
					flash_Data[CurSecNum].data[i] = flashdata[i];
				}			
			}
		}
			
	}
	
	public static int CalcDataCrc(byte[] data,int len)
	{
	    int i = 0;
	    int j = 0;
	    int sCRC = 0xFFFF;
	    for(i = 0; i < len; i++)
	    {
	        sCRC = sCRC ^ (data[i]&0xff) ;
	        for(j = 0; j < 8; j++)
	        {
	            if((sCRC & 0x01) == 1)
	            {
	            	sCRC = (sCRC ^ 0xA001);				
	            } 
	            sCRC = (sCRC >> 1) ;			        	
	        }
	   	       	        
	    }
	    
	    return (sCRC&0xffff);
	}
	
}
