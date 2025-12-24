package com.mycompany.canloader;

import java.io.File;
import java.util.ArrayList;
import java.util.List;



public class OUtils{
	
	private static List<ParamRow> param = new ArrayList<ParamRow>();
	private static ParamRow currentParam;
	public static List<ParamRow> getParam(){
		return param;
	}
	public static ParamRow getCurrentParam(){
		return currentParam;
	}
	public static void setCurrentParam(ParamRow param){
		currentParam = param;
	}
	
	/**
	 * String转Int
	 */
	public static Integer parseInt(String s){
		return parseInt(s, 0);
	}
	
	/**
	 * String转Int
	 */
	public static Integer parseInt(String s, int defaultValue){
		if (s == null && "".equals("")){
			return defaultValue;
		}
		try{
			return Integer.parseInt(s);
		} catch (NumberFormatException e){
			//e.printStackTrace();
		}
		return defaultValue;
	}
	
	public static void deleteFile(){
		File dirFile = new File(System.getProperty("user.dir")) ;
		if(!dirFile.exists()){
			Log.getInstance().info("Directory does not exist.");
			return;
		}
		File[] files = dirFile.listFiles() ;
		for (File file : files) {
			if(file.getName().startsWith("hs_err_pid")){
				if(file.delete())
					Log.getInstance().info("Deleted file: " + file.getAbsolutePath());
			}
		}
	}
}
