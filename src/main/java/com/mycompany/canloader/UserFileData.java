package com.mycompany.canloader;

public class UserFileData
{
	public int StartAddress = 0;
	public byte[] data;
	public int SectionDataNum = 0;
	public int CRC = 0;
	
	public UserFileData(int size){
		data = new byte[size];
	}
}
